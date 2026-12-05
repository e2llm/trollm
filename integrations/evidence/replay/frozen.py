#!/usr/bin/env python3
"""Prepare verified local model requests for the diagnostic APK and score returned sessions."""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile
from uuid import UUID

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import candidate  # noqa: E402
import compare_fitness  # noqa: E402
import frozen_metrics  # noqa: E402
from frozen_receipt import check_session_state, TERMINAL  # noqa: E402
import protocol  # noqa: E402
from delivery import case_results  # noqa: E402
from replay import coder, compare  # noqa: E402

FORMAT = 'trollm.frozen-calls.v1'
RESULT = 'trollm.frozen-call-results.v1'
MAX_REQUEST_FILE = 1024 * 1024
MAX_REPORT = 4 * MAX_REQUEST_FILE
TIMINGS = ('executorCallMs', 'firstSampledTokenMs', 'prefillMs', 'generationMs')
FINISHES = {'stop', 'length', 'timeout', 'grammar_reject', 'generate_error', 'unsupported-bitnet-grammar'}
require = protocol.require


def fingerprint(value):
    return compare.sha(protocol.canonical(value))


def read_labels(path):
    heading = protocol.document(compare.bounded(path, protocol.MAX_PACK))
    require(isinstance(heading, dict), 'Invalid labelled case pack.')
    if heading.get('format') == coder.FORMAT:
        return coder.load_cases(path)
    return protocol.load_pack(path)


def sampling(settings):
    protocol.fields(settings, ('contextTokens', 'temperature', 'topP', 'seed'))
    require(
        protocol.uint(settings['contextTokens'], 32)
        and 1 <= settings['contextTokens'] <= 32768
        and protocol.uint(settings['seed'], 32)
        and settings['seed'] != 0xFFFFFFFF,
        'Use a valid replay context and an explicit seed. The all-ones seed requests random sampling.',
    )
    normalized = dict(settings)
    for name, lower, upper in [('temperature', 0, 2), ('topP', 0, 1)]:
        value = settings[name]
        require(type(value) in (int, float) and lower <= value <= upper, 'Invalid replay sampling setting.')
        normalized[name] = struct.unpack('f', struct.pack('f', value))[0]
    require(normalized['topP'] > 0, 'Top-p is below the model adapter resolution.')
    return normalized


def native_classifier(stack, args, needed):
    if not needed and args.classifier is None and args.classifier_sha256 is None:
        return None
    require(
        args.classifier is not None and protocol.is_digest(args.classifier_sha256),
        'Coder labels require the pinned native classifier.',
    )
    handle = compare.pinned_file(stack, args.classifier, 64 * 1024 * 1024)
    require(
        handle[3] == args.classifier_sha256 and os.access(handle[0], os.X_OK),
        'Classifier digest or executable mode differs.',
    )
    return handle


def check_classifier(handle):
    if handle:
        path, stream, identity, digest, _ = handle
        stream.seek(0)
        require(hashlib.file_digest(stream, 'sha256').hexdigest() == digest, 'Pinned classifier changed.')
        compare.check_file(path, stream, identity)


def verified_calculator_grammar(classifier, contract, grammar):
    # The older classifier validates calculator replies without regenerating the request grammar.
    # Frozen execution also needs the exact unbound wire or closed argument projection.
    compare.check_file(*classifier[:3])
    fd = classifier[1].fileno()
    with tempfile.TemporaryFile() as output:
        process = subprocess.run(
            [f'/proc/self/fd/{fd}', '--grammar-sha256'],
            input=protocol.canonical(contract),
            stdout=output,
            stderr=subprocess.DEVNULL,
            pass_fds=(fd,),
            timeout=5,
            check=False,
        )
        require(process.returncode == 0 and output.tell() <= 256, 'The native frozen grammar check failed.')
        output.seek(0)
        result = protocol.document(output.read(257))
    require(
        result == {'grammarSha256': compare.sha(grammar.encode())},
        'Calculator grammar differs from the original supported projection.',
    )
    compare.check_file(*classifier[:3])


def check_pack(pack, labels, labels_sha, classifier):
    protocol.fields(
        pack, ('format', 'casePackSha256', 'sourceSha256', 'modelSha256', 'engine', 'settings', 'cases')
    )
    require(
        pack['format'] == FORMAT
        and pack['casePackSha256'] == labels_sha
        and all(protocol.is_digest(pack[k]) for k in ('sourceSha256', 'modelSha256'))
        and pack['engine'] in ('llamaCpp', 'bitnet'),
        'Frozen handoff origin, model or case pack differs.',
    )
    settings = sampling(pack['settings'])
    require(
        (pack['engine'] == 'bitnet') == (pack['modelSha256'] == candidate.BITNET)
        and (pack['engine'] != 'bitnet' or settings['contextTokens'] <= 4096),
        'Invalid engine and model pairing.',
    )
    cases = pack['cases']
    require(
        isinstance(cases, list) and 0 < len(cases) <= 16 and len(cases) == len(labels['cases']),
        'Select one to sixteen complete labelled cases.',
    )
    duration_ns = 0
    seen_links = set()
    for item, label in zip(cases, labels['cases']):
        protocol.fields(item, ('id', 'sourceEventSeq', 'sourceLinkSha256', 'requestSha256', 'request', 'contract'))
        req, contract = item['request'], item['contract']
        require(
            item['id'] == label['id']
            and protocol.uint(item['sourceEventSeq'])
            and item['sourceEventSeq'] > 0
            and protocol.is_digest(item['sourceLinkSha256'])
            and item['sourceLinkSha256'] not in seen_links,
            'Frozen case order or source identity differs.',
        )
        seen_links.add(item['sourceLinkSha256'])
        protocol.fields(req, ('prompt', 'grammarGbnf', 'maxTokens', 'maxDuration', 'stop'))
        require(
            req['prompt'] == label['query'] and item['requestSha256'] == fingerprint(req),
            'Frozen request differs from its selected case.',
        )
        grammar, stop, duration = req['grammarGbnf'], req['stop'], req['maxDuration']
        require(
            '\0' not in req['prompt']
            and (
                grammar is None
                or isinstance(grammar, str)
                and 0 < len(grammar.encode()) <= 65536
                and '\0' not in grammar
            )
            and isinstance(stop, list)
            and len(stop) <= 16
            and all(isinstance(s, str) and 0 < len(s.encode()) <= 1024 and '\0' not in s for s in stop)
            and protocol.uint(req['maxTokens'], 32)
            and 1 <= req['maxTokens'] <= 2048,
            'One request exceeds diagnostic limits.',
        )
        protocol.fields(duration, ('secs', 'nanos'))
        require(
            protocol.uint(duration['secs']) and protocol.uint(duration['nanos']) and duration['nanos'] < 10**9,
            'Use an exact, bounded original generation duration.',
        )
        window = duration['secs'] * 10**9 + duration['nanos']
        require(window > 0, 'Use a positive original generation duration.')
        duration_ns += window
        require(isinstance(contract, dict), 'Invalid frozen contract.')
        mode = contract.get('mode')
        if mode in compare.ROUTED_MODES:
            protocol.fields(contract, ('mode', 'modelFields', 'tools', 'routes', 'grammarSha256'))
            require(
                grammar is not None and contract['grammarSha256'] == compare.sha(grammar.encode()),
                'Routed grammar differs from its authored contract.',
            )
        else:
            protocol.fields(contract, ('mode', 'modelFields'))
            require(
                mode in ('prose', 'calculate')
                and (mode == 'prose') == (grammar is None)
                and (mode != 'prose' or contract['modelFields'] is None),
                'Invalid frozen completion or grammar.',
            )
        if labels['format'] == coder.FORMAT:
            coder.validate_label(classifier, contract, label['label'])
            if mode == 'calculate':
                verified_calculator_grammar(classifier, contract, grammar)
        else:
            require(mode == 'prose', 'A reasoner case requires a tool-free request.')
    require(duration_ns <= 600 * 10**9, 'The sum of captured case timeouts exceeds ten minutes.')


def prepare(args):
    labels, label_pin = read_labels(args.pack)
    is_coder = labels['format'] == coder.FORMAT
    model = candidate.model_descriptor(args.model, args.weights)
    contracts, events = {}, {}

    def select(key, event, task, node, root, request):
        if is_coder:
            contracts[key] = coder.coder_contract(event, task, node, root, request)
        else:
            compare.reasoner_contract(key, event, task, node, root, request)
            contracts[key] = {'mode': 'prose', 'modelFields': None}
        events[key] = fingerprint(event)

    queries = {c['id']: c['query'] for c in labels['cases']}
    requests, source = compare.replay_input(
        args, queries, select, slot='coder' if is_coder else 'reasoner', case_pack_sha=label_pin
    )
    if 'journalSha256' in source:
        require(
            source['coverage']['runStartRecords'] == 1 and source['coverage']['sequenceDiscontinuities'] == 0,
            'A direct source needs one contiguous original journal.',
        )
    source_pin = fingerprint(source)
    rows = []
    for key in queries:
        seq, request = requests[key]
        link = {'sourceSha256': source_pin, 'caseId': key, 'eventSeq': seq, 'eventProjectionSha256': events[key]}
        rows.append(
            {
                'id': key,
                'sourceEventSeq': seq,
                'sourceLinkSha256': fingerprint(link),
                'requestSha256': fingerprint(request),
                'request': request,
                'contract': contracts[key],
            }
        )
    pack = {
        'format': FORMAT,
        'casePackSha256': label_pin,
        'sourceSha256': source_pin,
        'modelSha256': model['sha256'],
        'engine': model.get('engine', 'llamaCpp'),
        'settings': {
            'contextTokens': model['ctx'],
            'temperature': model['temperature'],
            'topP': model['topP'],
            'seed': args.seed,
        },
        'cases': rows,
    }
    with ExitStack() as stack:
        handle = native_classifier(stack, args, is_coder)
        check_pack(pack, labels, label_pin, handle)
        check_classifier(handle)
    raw = protocol.canonical(pack) + b'\n'
    require(len(raw) <= MAX_REQUEST_FILE, 'Selected frozen inputs exceed one MiB.')
    if args.check is not None:
        require(
            compare.bounded(args.check, MAX_REQUEST_FILE) == raw, 'Frozen file differs from the original sources.'
        )
    else:
        protocol.write_new_private(args.output, raw)
    return {
        'packSha256': compare.sha(raw),
        'casePackSha256': label_pin,
        'sourceSha256': source_pin,
        'cases': len(rows),
        'originalRequestsVerified': True,
    }


def assess_reply(label, contract, row, classifier, is_coder):
    finish = row['finish']
    raw, digest, size = row.get('responseText'), row['rawReplySha256'], row['replyBytes']
    require(
        (digest is None and size is None) or (protocol.is_digest(digest) and protocol.uint(size)),
        'Invalid recorded reply fingerprint.',
    )
    require(
        (digest is None) == (finish in ('unsupported-bitnet-grammar', 'generate_error')),
        'Reply fingerprint conflicts with the native finish.',
    )
    if 'responseText' in row:
        require(
            isinstance(raw, str) and len(raw.encode()) == size and compare.sha(raw.encode()) == digest,
            'Returned text differs from its recorded bytes.',
        )
    if finish == 'unsupported-bitnet-grammar':
        return 'unsupported', None, None
    if finish != 'stop':
        return finish, False, {'outcome': 'timeout' if finish == 'timeout' else 'error'}
    require(digest is not None, 'A stopped call lacks its response fingerprint.')
    if is_coder:
        if raw is None:
            return 'reply-withheld', None, None
        decision = coder.classify(classifier, contract, raw)
        if decision['kind'] == 'invalid-reply':
            return 'invalid-reply', False, {'outcome': 'error'}
        return (
            decision['kind'],
            decision == label['label'],
            {'outcome': 'response', 'response': protocol.canonical(decision).decode()},
        )
    reference = label['reference'].encode()
    exact = size == len(reference) and digest == compare.sha(reference)
    if raw is None:
        return 'exact-text-fingerprint', exact, None
    return 'prose', exact, {'outcome': 'response', 'response': raw}


def projected_pack(labels, label_pin):
    if labels['format'] == protocol.PACK:
        return labels
    return {
        'format': protocol.PACK,
        'id': 'frozen-coder-' + label_pin,
        'cases': [
            {
                'id': case['id'],
                'scenario': labels['id'],
                'query': case['query'],
                'rubric': 'exact-text',
                'reference': protocol.canonical(case['label']).decode(),
            }
            for case in labels['cases']
        ],
    }


def measured_call(row, req, pack, runtime, elapsed):
    raw = row['metrics']
    if row['finish'] == 'unsupported-bitnet-grammar':
        require(raw == {}, 'An unsupported call has no native measurements.')
        return {}, {}
    protocol.fields(
        raw, (*TIMINGS, 'prepareMs', 'inputTokens', 'outputTokens', 'traceCallId', 'nativeSettings', 'capacity')
    )
    metrics = {k: raw[k] for k in (*TIMINGS, 'prepareMs', 'inputTokens', 'outputTokens') if raw[k] is not None}
    wall = raw['executorCallMs']
    require(
        protocol.uint(wall)
        and (elapsed is None or wall <= elapsed)
        and all(protocol.uint(v) for v in metrics.values())
        and all(metrics[k] <= wall for k in (*TIMINGS[1:], 'prepareMs') if k in metrics),
        'Invalid native call or phase timing.',
    )
    require(
        sum(metrics.get(k, 0) for k in ('prepareMs', 'prefillMs', 'generationMs')) <= wall,
        'The native generation phases exceed their call interval.',
    )
    trace_id = raw['traceCallId']
    require(
        trace_id is None
        or (isinstance(trace_id, str) and len(trace_id) == 32 and all(c in '0123456789abcdef' for c in trace_id)),
        'Invalid model trace identity.',
    )
    native = raw['nativeSettings']
    settings_keys = (*compare_fitness.THREAD_SETTINGS, 'engine', 'backend')
    if native is not None:
        protocol.fields(native, settings_keys)
    observed = {key: (native or {}).get(key) for key in settings_keys}
    ctx = pack['settings']['contextTokens']
    require(
        all(
            observed[k] is None or protocol.uint(observed[k], 32) and observed[k] > 0
            for k in compare_fitness.THREAD_SETTINGS
        )
        and observed['engine'] in (None, runtime)
        and observed['configuredContextTokens'] in (None, ctx)
        and (observed['backend'] is None or runtime == 'bitnet-i2s' and observed['backend'] == 'cpu')
        and (
            observed['batchTokens'] is None
            or observed['microBatchTokens'] is None
            or observed['microBatchTokens'] <= observed['batchTokens']
        ),
        'Invalid native execution settings.',
    )
    capacity = raw['capacity']
    tin, tout = raw['inputTokens'], raw['outputTokens']
    if row['finish'] == 'generate_error':
        require(tin is None and tout is None and capacity is None, 'Native generation failure has no token totals.')
    else:
        require(
            protocol.uint(tin, 32)
            and protocol.uint(tout, 32)
            and 0 < tin < ctx
            and tout <= min(req['maxTokens'], ctx - tin),
            'Native tokens exceed the selected context or output limit.',
        )
        require(
            tout > 0 or (row['replyBytes'] == 0 and raw['firstSampledTokenMs'] is None),
            'A call with zero generated tokens has no generated bytes or first sampled token time.',
        )
        if capacity is not None:
            protocol.fields(capacity, ('contextTokens', 'contextRemaining', 'effectiveMaxTokens'))
            require(
                all(protocol.uint(v, 32) for v in capacity.values())
                and capacity
                == {
                    'contextTokens': ctx,
                    'contextRemaining': ctx - tin,
                    'effectiveMaxTokens': min(ctx - tin, req['maxTokens']),
                },
                'Native capacity disagrees with input tokens or generation limit.',
            )
    return metrics, observed


def session(spec, labels, label_pin, evaluation_pin, classifier, classifier_pin, *, project_metrics=False):
    name, pack_path, expected_pin, report_path = spec
    protocol.identifier(name)
    pack_bytes = compare.bounded(Path(pack_path), MAX_REQUEST_FILE)
    require(
        protocol.is_digest(expected_pin) and compare.sha(pack_bytes) == expected_pin,
        'Frozen file differs from the trusted preparation digest.',
    )
    pack = protocol.document(pack_bytes)
    check_pack(pack, labels, label_pin, classifier)
    raw_report = compare.bounded(Path(report_path), MAX_REPORT)
    report, report_pin = protocol.document(raw_report), compare.sha(raw_report)
    check_session_state(report)
    require('capturedSource' not in report,
            'Locally captured replay has no independent labels for this scorer.')
    require(
        report['format'] == RESULT
        and report['packSha256'] == expected_pin
        and all(report[k] == pack[k] for k in ('casePackSha256', 'sourceSha256', 'modelSha256', 'engine'))
        and sampling(report['settings']) == sampling(pack['settings'])
        and protocol.uint(report['toolDispatches'])
        and report['toolDispatches'] == 0,
        'Report differs from the pinned replay or its configuration.',
    )
    run_id = report['runId']
    uid = UUID(run_id)
    require(uid.version == 4 and str(uid) == run_id, 'Invalid replay session ID.')
    target, device = report['executionPlatform'], report['device']
    require(target in ('android', 'linux') and isinstance(device, dict), 'Unrecognized replay execution platform.')
    revision = device.get('revision')
    require(
        isinstance(revision, str) and len(revision) == 40 and all(c in '0123456789abcdef' for c in revision),
        'Missing replay source revision.',
    )
    if target == 'android':
        protocol.fields(device, compare_fitness.DEVICE_FIELDS)
        require(
            all(
                isinstance(device[k], str) and len(device[k].encode()) <= 256
                for k in compare_fitness.DEVICE_FIELDS
                if k != 'androidSdk'
            ),
            'Invalid Android hardware profile.',
        )
        require(
            device.get('applicationId') in protocol.DIAGNOSTIC_APPLICATIONS
            and protocol.is_digest(device.get('apkSha256'))
            and protocol.uint(device.get('androidSdk'), 32)
            and device['androidSdk'] >= 33,
            'Invalid diagnostic APK provenance.',
        )
        device_name, build = device['model'], device['apkSha256']
    else:
        protocol.fields(device, ('architecture', 'buildSha256', 'revision'))
        device_name, build = device['architecture'], device['buildSha256']
        require(protocol.is_digest(build), 'Missing host build fingerprint.')
    protocol.label(device_name)
    consent, exported = report['contentCaptured'], report['includeContent']
    require(
        isinstance(consent, bool) and isinstance(exported, bool) and (not exported or consent),
        'Invalid replay content disposition.',
    )
    state, planned, completed, rows = report['state'], report['planned'], report['completed'], report['cases']
    require(
        state in TERMINAL
        and isinstance(rows, list)
        and protocol.uint(planned)
        and protocol.uint(completed)
        and len(rows) == completed <= planned == len(pack['cases'])
        and (state != 'succeeded' or planned == completed),
        'Choose a terminal replay with consistent case coverage.',
    )
    pending = report['pendingCase']
    if pending is not None:
        protocol.fields(pending, ('id', 'requestSha256'))
        require(
            state in ('interrupted', 'failed', 'cancelled')
            and completed < planned
            and pending == {k: pack['cases'][completed][k] for k in ('id', 'requestSha256')},
            'Pending case differs from the next unconfirmed request.',
        )
    require(
        isinstance(report.get('runtime'), str)
        and report['runtime'] == {'llamaCpp': 'llama.cpp', 'bitnet': 'bitnet-i2s'}[pack['engine']],
        'Replay engine and runtime name differ.',
    )
    details, observations = [], []
    counter = Counter()
    used_model = False
    omissions = 0
    for i, (item, label) in enumerate(zip(pack['cases'], labels['cases'])):
        case_id = item['id']
        if i >= completed:
            status = 'submission-unconfirmed' if pending is not None and pending['id'] == case_id else 'missing'
            details.append({'caseId': case_id, 'status': status, 'exact': None})
            counter[status] += 1
            continue
        row = rows[i]
        require(
            all(row[k] == item[k] for k in ('id', 'sourceEventSeq', 'sourceLinkSha256', 'requestSha256'))
            and protocol.uint(row['sourceEventSeq'])
            and row['finish'] in FINISHES
            and isinstance(row['contentOmitted'], bool)
            and ('responseText' not in row or exported),
            'A result belongs to a different request or contains unapproved reply text.',
        )
        grammar = item['request']['grammarGbnf']
        require(
            row['grammarSha256'] == (compare.sha(grammar.encode()) if grammar is not None else None),
            'Reported grammar fingerprint differs.',
        )
        unsupported = pack['engine'] == 'bitnet' and grammar is not None
        require(
            (row['finish'] == 'unsupported-bitnet-grammar') == unsupported
            and row['modelState'] == (None if unsupported else 'reused-model' if used_model else 'fresh-model'),
            'Reported execution mode conflicts with the selected grammar.',
        )
        used_model = used_model or not unsupported
        size = row['replyBytes']
        require(size is None or protocol.uint(size), 'Invalid reply length.')
        omitted = consent and size is not None and size > 24 * 1024
        require(
            row['contentOmitted'] == omitted
            and ('responseText' in row) == (exported and size is not None and not omitted),
            'Reply disclosure differs from the selected scope.',
        )
        omissions += omitted
        status, exact, semantic = assess_reply(
            label, item['contract'], row, classifier, labels['format'] == coder.FORMAT
        )
        metrics, observed = measured_call(row, item['request'], pack, report['runtime'], report['elapsedMs'])
        counter[status] += 1
        details.append(
            {
                'caseId': case_id,
                'status': status,
                'exact': exact,
                'finish': row['finish'],
                'modelState': row['modelState'],
                'replySha256': row['rawReplySha256'],
                'metrics': metrics,
                'observedSettings': observed,
                'preparationAsync': False,
            }
        )
        if unsupported:
            continue
        trial_pin = fingerprint(
            {
                'run': run_id,
                'pack': expected_pin,
                'case': case_id,
                'candidate': name,
                'reportedReply': row['rawReplySha256'],
                'classifier': classifier_pin,
            }
        )
        trial = {
            'id': 'frozen-' + trial_pin,
            'caseId': case_id,
            'casePackSha256': evaluation_pin,
            'candidate': name,
            'modelSha256': pack['modelSha256'],
            'settingsSha256': fingerprint(sampling(pack['settings'])),
            'runtimeRevision': revision,
        }
        source = {
            'kind': 'device' if target == 'android' else 'host',
            'name': 'Frozen local model call',
            'sha256': report_pin,
            'revision': revision,
        }
        base = {'format': protocol.FORMAT, 'source': source, 'trial': trial}
        if semantic is not None:
            observations.append(dict(base, id=trial['id'] + '-semantic', axis='semanticQuality', data=semantic))
        measurements = {
            'device': device_name,
            'model': pack['modelSha256'],
            'runtime': report['runtime'],
            'precision': 'unreported',
            'contextTokens': pack['settings']['contextTokens'],
            'requestedCompute': 'local',
            'method': row['modelState'],
            'metrics': metrics,
            'toolVersions': {'replayBuildSha256': build},
        }
        if observed.get('backend') is not None:
            measurements['actualCompute'] = observed['backend']
        observations.append(dict(base, id=trial['id'] + '-fitness', axis='deviceFitness', data=measurements))
    require(
        protocol.uint(report['contentOmissions']) and report['contentOmissions'] == omissions,
        'Reported omission count differs from the saved case evidence.',
    )
    known = [d['exact'] for d in details if d['exact'] is not None]
    failed = sum(counter[k] for k in ('invalid-reply', 'length', 'timeout', 'grammar_reject', 'generate_error'))
    result = {
        'candidate': name,
        'executionPlatform': target,
        'device': device,
        'buildSha256': build,
        'runId': run_id,
        'reportSha256': report_pin,
        'packSha256': expected_pin,
        'settings': pack['settings'],
        'modelSha256': pack['modelSha256'],
        'sourceSha256': pack['sourceSha256'],
        'state': state,
        'preparation': report['preparation'],
        'hardwareProfile': report['hardwareProfile'],
        'sampleCount': len(report['deviceSamples']),
        'omittedSamples': report['omittedDeviceSamples'],
        'planned': planned,
        'confirmedModelCalls': completed - counter['unsupported'],
        'pendingCase': pending,
        'knownCorrect': sum(known),
        'knownIncorrect': len(known) - sum(known) - failed,
        'failedCalls': failed,
        'unscored': planned - len(known),
        'percentCorrectAmongScored': 100 * sum(known) / len(known) if known else None,
        'percentConfirmedCorrectOfPlanned': 100 * sum(known) / planned,
        'outcomes': dict(counter),
        'cases': details,
    }
    metrics = None
    if project_metrics:
        metrics = frozen_metrics.build(
            report, pack, result, settings_sha256=fingerprint(sampling(pack['settings'])),
            classifier_sha256=classifier_pin,
        )
    return result, pack, observations, metrics


def paired(left, right, vary):
    wins = losses = ties = 0
    times = {key: [] for key in TIMINGS}
    exclusions = Counter()
    for a, b in zip(left['cases'], right['cases']):
        if a['exact'] is None or b['exact'] is None:
            continue
        wins += b['exact'] and not a['exact']
        losses += a['exact'] and not b['exact']
        ties += a['exact'] == b['exact']
        if not (
            a['exact']
            and b['exact']
            and a['modelState'] == b['modelState']
            and sampling(left['settings']) == sampling(right['settings'])
        ):
            continue
        if left['executionPlatform'] != right['executionPlatform'] or left['buildSha256'] != right['buildSha256']:
            exclusions['different-platform-or-build'] += 1
            continue
        if (vary == 'model' and left['device'] != right['device']) or (
            vary == 'device' and left['modelSha256'] != right['modelSha256']
        ):
            exclusions['different-control'] += 1
            continue
        scope = compare_fitness.fitness_scope(a, b)
        if scope != 'matched' or a['observedSettings']['engine'] is None or b['observedSettings']['engine'] is None:
            exclusions[scope if scope != 'matched' else 'unmeasured-engine'] += 1
            continue
        am, bm = a['metrics'], b['metrics']
        if not all(am.get(k, 0) > 0 and am[k] == bm.get(k) for k in ('inputTokens', 'outputTokens')):
            continue
        for key in TIMINGS:
            if key in am and key in bm:
                times[key].append({'caseId': a['caseId'], 'baselineMs': am[key], 'candidateMs': bm[key]})
    return {
        'baseline': left['candidate'],
        'candidate': right['candidate'],
        'knownPairs': wins + losses + ties,
        'candidateOnlyCorrect': wins,
        'baselineOnlyCorrect': losses,
        'ties': ties,
        'unscoredPairs': left['planned'] - wins - losses - ties,
        'vary': vary,
        'timingScopeExclusions': dict(exclusions),
        'matchedExactTimingPairs': times,
    }


def score(args):
    require(1 <= len(args.run) <= 2, 'Select one session or one pair of sessions.')
    labels, label_pin = read_labels(args.pack)
    portable = projected_pack(labels, label_pin)
    projected_pin = fingerprint(portable)
    sessions, observations, packs, metrics = [], [], [], []
    metrics_dir = getattr(args, 'session_metrics', None)
    with ExitStack() as stack:
        handle = native_classifier(stack, args, labels['format'] == coder.FORMAT)
        for spec in args.run:
            result, pack, rows, measurement = session(
                spec, labels, label_pin, projected_pin, handle, handle[3] if handle else None,
                project_metrics=metrics_dir is not None,
            )
            sessions.append(result)
            packs.append(pack)
            observations.extend(rows)
            if measurement is not None:
                metrics.append(measurement)
        check_classifier(handle)
    result = {
        'format': 'trollm.frozen-call-comparison.v1',
        'casePackSha256': label_pin,
        'classifierSha256': handle[3] if handle else None,
        'sessions': sessions,
    }
    if len(sessions) == 2:
        left, right = sessions
        require(
            left['runId'] != right['runId']
            and left['candidate'] != right['candidate']
            and packs[0]['sourceSha256'] == packs[1]['sourceSha256']
            and packs[0]['cases'] == packs[1]['cases'],
            'Paired sessions need distinct identities and the same verified source requests and contracts.',
        )
        result['paired'] = paired(left, right, args.vary)
    provider_dir = getattr(args, 'recorded_provider', None)
    if args.case_results is not None or provider_dir is not None:
        require(observations, 'No confirmed model calls to export. Save the local comparison to retain coverage.')
        document = {
            'format': case_results.FORMAT,
            'casePackSha256': projected_pin,
            'pack': portable,
            'observations': observations,
        }
        raw = protocol.canonical(document) + b'\n'
        require(len(raw) <= case_results.MAX_BYTES, 'Selected case results exceed the receiver limit.')
        case_results.checked(document)
        result['caseResultsSha256'] = compare.sha(raw)
        if provider_dir is None:
            protocol.write_new_private(args.case_results, raw)
        else:
            output = protocol.canonical(result) + b'\n'
            protocol.write_new_private_directory(provider_dir, {
                'case-results.json': raw, 'comparison.json': output,
            })
            result['recordedProvider'] = {'comparisonSha256': compare.sha(output),
                                          'caseResultsSha256': result['caseResultsSha256']}
    elif metrics_dir is not None:
        result['sessionMetrics'] = frozen_metrics.write_sessions(metrics_dir, metrics)
    elif args.output is not None:
        protocol.write_new_private(args.output, protocol.canonical(result) + b'\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    build = commands.add_parser(
        'prepare', help='verify original native requests and prepare a label-free phone file'
    )
    build.add_argument('--flow', required=True, type=Path)
    build.add_argument('--flow-sha256', required=True)
    build.add_argument('--requests', type=Path, help='reviewed case-to-event map for a single source')
    compare.add_replay_input_arguments(build)
    build.add_argument('--model', required=True, type=Path, help='local candidate model descriptor')
    build.add_argument('--weights', type=Path, help='also verify the GGUF on this workstation')
    build.add_argument('--seed', type=int, default=42)
    save = build.add_mutually_exclusive_group(required=True)
    save.add_argument('--output', type=Path, help='new private JSON containing the selected prompts')
    save.add_argument('--check', type=Path, help='reconstruct and verify a previously prepared file')
    assess = commands.add_parser('score', help='check a returned export or compare two sessions')
    assess.add_argument(
        '--run', nargs=4, action='append', required=True, metavar=('NAME', 'FROZEN_FILE', 'SHA256', 'REPORT')
    )
    assess.add_argument(
        '--vary',
        choices=('model', 'device'),
        default='model',
        help='quantity deliberately varied for paired timing',
    )
    out = assess.add_mutually_exclusive_group()
    out.add_argument('--output', type=Path, help='new local comparison with counts and measured timings')
    out.add_argument(
        '--case-results', type=Path, help='new provider envelope containing queries, labels and shared decisions'
    )
    out.add_argument(
        '--session-metrics', type=Path, metavar='NEW_DIRECTORY',
        help='new private directory containing one numerical MLflow archive per selected session',
    )
    out.add_argument(
        '--recorded-provider', type=Path, metavar='NEW_DIRECTORY',
        help='new private directory containing a scored comparison and its pinned, content-bearing case results',
    )
    for command in (build, assess):
        command.add_argument(
            '--pack', type=Path, required=True, help='independent coder or exact-text reasoner labels'
        )
        command.add_argument(
            '--classifier', type=Path, help='native coder_replay_reply executable for coder labels'
        )
        command.add_argument('--classifier-sha256')
    args = parser.parse_args()
    try:
        result = prepare(args) if args.command == 'prepare' else score(args)
        if args.command == 'score' and args.session_metrics is not None:
            result = {'sessionMetrics': result['sessionMetrics']}
        elif args.command == 'score' and args.recorded_provider is not None:
            result = {'recordedProvider': result['recordedProvider']}
        print(protocol.canonical(result).decode())
    except protocol.EvidenceError as error:
        parser.exit(1, f'Frozen replay refused: {error}\n')
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
        tarfile.TarError,
        yaml.YAMLError,
        subprocess.SubprocessError,
    ):
        parser.exit(1, 'Frozen replay refused an invalid file or local classifier.\n')


if __name__ == '__main__':
    main()
