"""Verify a reviewed ordinary Android content checkpoint for offline model replay."""

from pathlib import Path
import re
import sys

import protocol
from model_check import BITNET_DIGEST
from replay.compare import bounded, installed_requests, reasoner_contract, reviewed_selection, sha
from run_evidence import MAIN_EVENTS, digest, document, is_digest, read_capture_bytes, require, uint
from run_metrics import context_key

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'scripts/android'))
from verify_segment_archive import RUN, check_event_receipt, compare_request, join_call, projected_object  # noqa: E402


SOURCE_KIND = 'verified-android-worker-checkpoint'
ASSOCIATION = 'exact-reviewed-checkpoint-with-canonical-capture-and-original-event-receipt-links'
MAX_CHECKPOINT = 4 * 1024 * 1024
MAX_CAPTURE_TEXT = 256 * 1024
MAX_JOURNAL_RECORDS = 512
MAX_JOURNAL_RETAINED = 512 * 1024
MAX_RECEIPTS = 128
MAX_CONTENT_CALLS = 32
BITNET_MAX_CTX = 4096  # crates/trollm-models/src/bitnet_profile.rs
STATES = ('running', 'paused', 'succeeded', 'failed', 'cancelled', 'worker-error')
FINISHES = (None, 'stop', 'length', 'timeout', 'grammar-reject')
ENGINES = {'llamaCpp': 'llama.cpp', 'bitnet': 'bitnet-i2s'}
SOURCE_PINS = ('checkpointSha256', 'contentCanonicalSha256', 'flowSha256', 'installationSha256',
               'entryFlowSha256', 'registrySha256', 'casePackSha256', 'selectionSha256', 'apkSha256',
               'runSha256', 'workerSha256')
LINK_PINS = ('eventSha256', 'requestSha256', 'recordedModelSha256', 'planSha256', 'attemptContextSha256',
             'eventProjectionSha256', 'receiptSha256', 'captureCallSha256')


def identity(value):
    return isinstance(value, str) and RUN.fullmatch(value) is not None


def revision(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{40}', value) is not None


def check_model(model):
    protocol.fields(model, ('slotSha256', 'modelSha256', 'engine', 'contextTokens', 'temperature', 'topP'))
    require(is_digest(model['slotSha256']) and is_digest(model['modelSha256'])
            and model['engine'] in ENGINES and uint(model['contextTokens'], 32) and model['contextTokens'] > 0
            and type(model['temperature']) in (int, float) and 0 <= model['temperature'] <= 2
            and type(model['topP']) in (int, float) and 0 < model['topP'] <= 1,
            'Invalid original model pin or settings.')
    # Mirrors ModelEngine::validate_asset. The worker inventory has no byte size.
    bitnet = model['engine'] == 'bitnet'
    require(bitnet == (model['modelSha256'] == BITNET_DIGEST)
            and (not bitnet or model['contextTokens'] <= BITNET_MAX_CTX), 'Invalid original BitNet model asset or context.')


def ordered(rows, sequence, start, end, maximum):
    require(isinstance(rows, list) and len(rows) <= maximum, 'Invalid checkpoint record count.')
    indexed = {}
    previous = start
    for row in rows:
        require(isinstance(row, dict), 'Invalid checkpoint row.')
        seq = sequence(row)
        require(uint(seq) and previous < seq <= end, 'Checkpoint sequence is unordered, duplicated or outside its worker window.')
        indexed[seq] = row
        previous = seq
    return indexed


def journal_size_floor(value):
    # Rust and Python can render floating-point numbers differently. An
    # integer digit gives a lower bound for each float in compact UTF-8 JSON.
    if isinstance(value, dict):
        return {key: journal_size_floor(item) for key, item in value.items()}
    if isinstance(value, list):
        return [journal_size_floor(item) for item in value]
    return 0 if type(value) is float else value


def event_fingerprint(event):
    def check_value(value):
        if isinstance(value, dict):
            for item in value.values():
                check_value(item)
        elif isinstance(value, list):
            for item in value:
                check_value(item)
        elif type(value) in (int, float):
            require(type(value) is int and -(1 << 63) <= value < (1 << 64),
                    'Selected model event contains a number outside lossless native event encoding.')

    # EventLog emits this envelope first, then serde_json::Value's sorted
    # payload. Model calls have integer metrics and no floating-point fields.
    # Refuse unknown numerical encodings instead of approximating Rust floats.
    check_value(event)
    envelope = ('ts', 'runId', 'seq', 'type')
    order = (*envelope, *sorted(event.keys() - set(envelope)))
    encoded = [protocol.canonical(key) + b':' + protocol.canonical(event[key]) for key in order]
    return sha(b'{' + b','.join(encoded) + b'}')


def journal_rows(journal, run_id, *, main):
    require(isinstance(journal, dict), 'Missing checkpoint journal projection.')
    if not main and journal.get('state') in ('absent', 'unavailable'):
        protocol.fields(journal, ('state', 'records'))
        require(journal['records'] == [], 'Unexpected rows in an unavailable journal projection.')
        return {}, dict(state=journal['state'], firstSequenceExclusive=None, sourceLastSeq=None,
                        records=0, omittedRecords=0, unknownSequenceGaps=None)
    protocol.fields(journal, ('state', 'records', 'firstSequenceExclusive', 'sourceLastSeq', 'omittedRecords'))
    start, end, omitted = (journal[k] for k in ('firstSequenceExclusive', 'sourceLastSeq', 'omittedRecords'))
    require(uint(start) and uint(end) and end >= start and uint(omitted)
            and journal['state'] == ('bounded' if omitted else 'complete'), 'Invalid checkpoint journal boundary or omissions.')

    def event_sequence(row):
        protocol.fields(row, ('originalSha256', 'redactedFields', 'event'))
        event = row['event']
        require(is_digest(row['originalSha256']) and uint(row['redactedFields']) and isinstance(event, dict)
                and event.get('runId') == run_id and uint(event.get('ts'))
                and isinstance(event.get('type'), str) and (not main or event['type'] in MAIN_EVENTS),
                'Invalid checkpoint journal projection or run identity.')
        return event.get('seq')

    rows = ordered(journal['records'], event_sequence, start, end, MAX_JOURNAL_RECORDS)
    require(sum(len(protocol.canonical(journal_size_floor(row))) for row in rows.values()) <= MAX_JOURNAL_RETAINED,
            'Checkpoint journal records exceed the native retained byte bound.')
    gaps = end - start - len(rows) - omitted
    require(gaps >= 0 and (not main or gaps == 0),
            'Checkpoint main interval contains unexplained sequence gaps or invalid omissions.')
    return rows, dict(state=journal['state'], firstSequenceExclusive=start, sourceLastSeq=end,
                      records=len(rows), omittedRecords=omitted, unknownSequenceGaps=gaps)


def exact_capture(report):
    provenance = report['contentProvenance']
    protocol.fields(provenance, ('canonicalOriginalSha256', 'redactedFields', 'exactReplay'))
    require(provenance['exactReplay'] is True and uint(provenance['redactedFields'])
            and provenance['redactedFields'] == 0 and is_digest(provenance['canonicalOriginalSha256']),
            'Checkpoint must retain the exact unredacted model capture.')
    # serde_json::Value uses ordered maps. The validated capture has only
    # strings, nulls and bounded integers, so compact UTF-8 JSON with sorted
    # keys matches the native serialization without approximating float output.
    content = report['content']
    raw = protocol.canonical(content)
    run, cases, omitted = read_capture_bytes(raw)
    require(run == report['runId'] and sha(raw) == provenance['canonicalOriginalSha256'],
            'Canonical original model capture fingerprint or run identity differs.')
    require(uint(report['contentCalls']) and report['contentCalls'] == len(cases)
            and uint(report['omittedContentCalls']) and report['omittedContentCalls'] == omitted,
            'Checkpoint model capture totals or omission counts differ.')
    total = 0
    for call in content['calls']:
        require('responseText' in call, 'Checkpoint capture omits the original response field.')
        request = call['request']
        total += sum(len(s.encode('utf-8')) for s in (request['prompt'], request['grammarGbnf'],
                                                     call['responseText'], *request['stop']) if s is not None)
    require(total <= MAX_CAPTURE_TEXT, 'Checkpoint model capture exceeds the native text bound.')
    return content['calls'], provenance['canonicalOriginalSha256']


def receipt_sequence(row, models):
    require(is_digest(row.get('eventSha256')) and is_digest(row.get('slotSha256'))
            and row['slotSha256'] in models and all(is_digest(row.get(key)) for key in
                ('taskRefSha256', 'nodeSha256', 'requestPromptSha256'))
            and uint(row.get('modelCallOrdinal')) and row['modelCallOrdinal'] > 0
            and uint(row.get('requestPromptUtf8Bytes')) and 'grammarSha256' in row
            and (row['grammarSha256'] is None or is_digest(row['grammarSha256']))
            and type(row.get('failed')) is bool and 'finishReason' in row and row['finishReason'] in FINISHES
            and row['failed'] == (row['finishReason'] is None), 'Invalid checkpoint model receipt.')
    io = row['modelIo']
    protocol.fields(io, ('maxTokens', 'maxDuration', 'response', 'stopSha256', 'firstSampledTokenMs'))
    duration = io['maxDuration']
    response = io['response']
    protocol.fields(duration, ('secs', 'nanos'))
    protocol.fields(response, ('sha256', 'utf8Bytes'))
    require(uint(io['maxTokens'], 32) and (duration == {'secs': None, 'nanos': None}
            or (uint(duration['secs']) and uint(duration['nanos'], 32) and duration['nanos'] < 1_000_000_000))
            and isinstance(io['stopSha256'], list) and len(io['stopSha256']) <= 64
            and all(is_digest(stop) for stop in io['stopSha256'])
            and (io['firstSampledTokenMs'] is None or uint(io['firstSampledTokenMs']))
            and (response == {'sha256': None, 'utf8Bytes': None} if row['failed'] else
                 is_digest(response['sha256']) and uint(response['utf8Bytes'])),
            'Invalid checkpoint numerical request or response evidence.')
    if 'caseId' in row:
        protocol.identifier(row['caseId'])
        require(row.get('trialOutcome') in ('response', 'timeout', 'error'), 'Missing checkpoint case outcome.')
    else:
        require('trialOutcome' not in row, 'Checkpoint case outcome lacks a case ID.')
    return row.get('seq')


def check_recorded_settings(receipt, model):
    settings = projected_object(projected_object(receipt, 'diagnostics'), 'settings')
    context = settings.get('configuredContextTokens')
    engine = settings.get('engine')
    require((context is None or (uint(context, 32) and context == model['contextTokens']))
            and (engine is None or engine == ENGINES[model['engine']]),
            'Checkpoint model receipt differs from the original configured model.')


def read_checkpoint(path, expected, slot):
    raw = bounded(path, MAX_CHECKPOINT)
    require(is_digest(expected) and sha(raw) == expected, 'Reviewed checkpoint fingerprint differs.')
    report = document(raw)
    require(report.get('format') == 'trollm.android-diagnostic.v1' and report.get('level') == 'content'
            and report.get('nativeRuntime') == 'trollm-uniffi' and 'modelCheck' not in report,
            'Select an ordinary Android content checkpoint.')
    require(identity(report.get('runId')) and identity(report.get('workerId'))
            and is_digest(report.get('flowSha256')) and is_digest(report.get('installationSha256'))
            and type(report.get('resumedWorker')) is bool and report.get('workerState') in STATES,
            'Invalid checkpoint worker, run or installation identity.')
    device = report.get('device')
    require(isinstance(device, dict) and device.get('applicationId') in protocol.DIAGNOSTIC_APPLICATIONS
            and is_digest(device.get('apkSha256')) and revision(device.get('revision'))
            and uint(device.get('androidSdk'), 32) and device['androidSdk'] >= 33,
            'Invalid original diagnostic build pin.')
    source_pack = report.get('casePackSha256')
    if 'casePackSha256' in report:
        require(is_digest(source_pack) and isinstance(report.get('evaluationCaseIds'), list)
                and 0 < len(report['evaluationCaseIds']) <= MAX_CONTENT_CALLS, 'Invalid checkpoint case pack identity.')
        for case_id in report['evaluationCaseIds']:
            protocol.identifier(case_id)
        require(len(set(report['evaluationCaseIds'])) == len(report['evaluationCaseIds']),
                'Checkpoint case labels are duplicated.')
    else:
        require('evaluationCaseIds' not in report, 'Checkpoint case labels lack an original case pack pin.')
    models = {}
    require(isinstance(report['models'], list) and len(report['models']) <= 128, 'Invalid checkpoint model inventory.')
    for model in report['models']:
        check_model(model)
        require(model['slotSha256'] not in models, 'Duplicate checkpoint model slot.')
        models[model['slotSha256']] = model
    model = models.get(digest(slot))
    require(model is not None, 'Checkpoint lacks an exact original model pin for this slot.')

    protocol.fields(report['journals'], ('main', 'proxy'))
    main, main_scope = journal_rows(report['journals']['main'], report['runId'], main=True)
    _, proxy_scope = journal_rows(report['journals']['proxy'], report['runId'], main=False)
    start, end = main_scope['firstSequenceExclusive'], main_scope['sourceLastSeq']
    require(report['resumedWorker'] == (start > 0), 'Checkpoint worker start differs from the main interval.')
    receipts = ordered(report['modelCalls'], lambda row: receipt_sequence(row, models), start, end, MAX_RECEIPTS)
    captures, capture_pin = exact_capture(report)
    captures = ordered(captures, lambda row: row['eventSeq'], start, end, MAX_CONTENT_CALLS)
    omitted_receipts = report.get('omittedReceipts')
    require(uint(omitted_receipts) and (omitted_receipts == 0 or len(receipts) == MAX_RECEIPTS),
            'Invalid checkpoint receipt omission count.')
    retained_models = {seq for seq, row in main.items() if row['event']['type'] == 'model_call'}
    referenced_models = set(receipts) | set(captures)
    total_calls = len(receipts) + omitted_receipts
    require(total_calls == len(captures) + report['omittedContentCalls']
            and not (referenced_models & (main.keys() - retained_models))
            and len(referenced_models | retained_models) <= total_calls <= len(retained_models) + main_scope['omittedRecords'],
            'Checkpoint capture, receipt and main journal model-call totals disagree.')
    if omitted_receipts:
        last_receipt = max(receipts)
        require(all(seq in receipts for seq in retained_models | captures.keys() if seq <= last_receipt),
                'Checkpoint receipt omissions interrupt the retained model-call prefix.')
    for seq in receipts.keys() & main.keys():
        row, receipt = main[seq], receipts[seq]
        require(row['originalSha256'] == receipt['eventSha256'], 'Checkpoint main event and numerical receipt fingerprint differs.')
        if row['redactedFields'] == 0:
            check_event_receipt(row['event'], receipt, diagnostics=True)
    for seq in receipts.keys() & captures.keys():
        compare_request(captures[seq], receipts[seq])

    starts = [seq for seq, row in main.items() if row['event']['type'] == 'run_started']
    if report['resumedWorker']:
        require(not starts, 'A resumed checkpoint overlaps the original run start.')
        start_marker = next((seq for seq, row in main.items() if row['event']['type'] == 'resumed'
                             and row['redactedFields'] == 0), None)
        require(start_marker is not None, 'Resumed checkpoint lacks a retained resume marker.')
        pre_marker_models = [seq for seq in retained_models | referenced_models if seq < start_marker]
        if pre_marker_models:
            first_model = min(pre_marker_models)
            require(sum(seq < first_model for seq in main) < first_model - start - 1,
                    'Resumed checkpoint records model calls before any possible resume marker.')
    else:
        require(starts == [1] and main[1]['redactedFields'] == 0, 'A fresh checkpoint lacks its original run-start projection.')
        start_marker = 1
    terminal = [row['event'] for row in main.values() if row['event']['type'] == 'run_ended']
    state = report['workerState']
    if terminal:
        require(len(terminal) == 1 and terminal[0]['seq'] == end and (state == 'worker-error'
                or terminal[0].get('outcome') in {'succeeded': ('succeeded', 'partial'), 'failed': ('failed', 'cancelled'),
                    'cancelled': ('cancelled',)}.get(state, ())), 'Checkpoint worker state disagrees with the main journal.')
    elif state in ('succeeded', 'failed', 'cancelled'):
        require(end not in main, 'Checkpoint terminal journal evidence disagrees with worker state.')
    elif state == 'paused' and end in main:
        require(main[end]['event']['type'] == 'paused', 'Checkpoint pause disagrees with the main journal.')
    attempts = set()
    for seq in retained_models:
        row = main[seq]
        if row['redactedFields'] == 0:
            event = row['event']
            context = context_key(event.get('attemptContext'))
            ordinal = event.get('modelCallOrdinal')
            require(context is not None and uint(ordinal) and ordinal > 0 and (*context, ordinal) not in attempts,
                    'Checkpoint model call identity is missing or duplicated.')
            attempts.add((*context, ordinal))

    calls = {}
    for seq in captures.keys() & receipts.keys() & retained_models:
        captured, receipt, row = captures[seq], receipts[seq], main[seq]
        event = row['event']
        if seq <= start_marker or row['redactedFields'] or event.get('slot') != slot:
            continue
        check_recorded_settings(receipt, model)
        calls[seq] = join_call(captured, event, receipt, row['originalSha256'], model['modelSha256'])
        calls[seq].update(eventProjectionSha256=sha(protocol.canonical(event)),
                          receiptSha256=sha(protocol.canonical(receipt)),
                          captureCallSha256=sha(protocol.canonical(captured)))
    coverage = dict(main=main_scope, proxy=proxy_scope,
                    receipts=dict(records=len(receipts), omittedRecords=omitted_receipts),
                    requests=dict(records=len(captures), omittedRecords=report['omittedContentCalls']))
    return report, list(main.values()), calls, model, capture_pin, coverage


def checkpoint_source_requests(queries, selections, checkpoint, checkpoint_sha, flow_file, flow_sha,
                               check_task=reasoner_contract, *, slot='reasoner', case_pack_sha=None):
    require(is_digest(case_pack_sha) and slot in ('reasoner', 'coder'),
            'Checkpoint replay requires an independent reviewed case pack and an eligible model slot.')
    selection, selection_sha = reviewed_selection(queries, selections)
    report, main, calls, model, capture_pin, coverage = read_checkpoint(checkpoint, checkpoint_sha, slot)
    original = {key: report[key] for key in ('flowSha256', 'installationSha256', 'resumedWorker')}
    original.update(casePackSha256=report.get('casePackSha256'), evaluationCaseIds=report.get('evaluationCaseIds', []))
    selected, links, entry_sha, registry_sha = installed_requests(
        queries, selection, original, [{'data': row['event'], 'redactedFields': row['redactedFields']} for row in main],
        calls, flow_file, flow_sha, check_task, slot=slot, case_pack_sha=case_pack_sha, input_only=True, checkpoint=True,
    )
    for link in links.values():
        call = calls[link['eventSeq']]
        require(event_fingerprint(call['event']) == link['eventSha256'],
                'Selected checkpoint event differs from the original native event fingerprint.')
        link.update({name: call[name] for name in ('eventProjectionSha256', 'receiptSha256', 'captureCallSha256')})
    source = dict(kind=SOURCE_KIND, archiveAssociation=ASSOCIATION, checkpointSha256=checkpoint_sha,
                  contentCanonicalSha256=capture_pin, runSha256=digest(report['runId']), workerSha256=digest(report['workerId']),
                  installationSha256=report['installationSha256'], entryFlowSha256=entry_sha, flowSha256=flow_sha,
                  registrySha256=registry_sha, casePackSha256=case_pack_sha, selectionSha256=selection_sha,
                  sourceCasePackSha256=original['casePackSha256'], resumedWorker=report['resumedWorker'],
                  workerState=report['workerState'], apkSha256=report['device']['apkSha256'],
                  runtimeRevision=report['device']['revision'], coverage=coverage, recordedModel=model, cases=links)
    check_source(source, queries, case_pack_sha=case_pack_sha, slot=slot)
    return selected, source


def check_source(source, case_ids, *, case_pack_sha=None, slot=None):
    """Validate retained checkpoint links without reopening the original private file."""
    protocol.fields(source, ('kind', 'archiveAssociation', *SOURCE_PINS, 'sourceCasePackSha256',
                             'workerState', 'resumedWorker', 'runtimeRevision', 'coverage', 'recordedModel', 'cases'))
    require(source['kind'] == SOURCE_KIND and source['archiveAssociation'] == ASSOCIATION
            and all(is_digest(source[key]) for key in SOURCE_PINS)
            and source['workerState'] in STATES and type(source['resumedWorker']) is bool and revision(source['runtimeRevision'])
            and (case_pack_sha is None or source['casePackSha256'] == case_pack_sha)
            and source['sourceCasePackSha256'] in (None, source['casePackSha256']),
            'Invalid retained checkpoint identity or pin.')
    model = source['recordedModel']
    check_model(model)
    coverage = source['coverage']
    protocol.fields(coverage, ('main', 'proxy', 'receipts', 'requests'))
    for name in ('main', 'proxy'):
        summary = coverage[name]
        protocol.fields(summary, ('state', 'firstSequenceExclusive', 'sourceLastSeq', 'records', 'omittedRecords',
                                  'unknownSequenceGaps'))
        start, end, omitted, gaps, records = (summary[k] for k in ('firstSequenceExclusive', 'sourceLastSeq',
            'omittedRecords', 'unknownSequenceGaps', 'records'))
        require(uint(records) and records <= MAX_JOURNAL_RECORDS and uint(omitted), 'Invalid retained journal counts.')
        if name == 'proxy' and summary['state'] in ('absent', 'unavailable'):
            require(start is end is gaps is None and records == omitted == 0, 'Invalid unobserved proxy coverage.')
        else:
            require(uint(start) and uint(end) and uint(gaps) and end - start == records + omitted + gaps
                    and summary['state'] == ('bounded' if omitted else 'complete')
                    and (name == 'proxy' or (gaps == 0 and source['resumedWorker'] == (start > 0))),
                    'Invalid retained journal scope.')
    for name, limit in (('receipts', MAX_RECEIPTS), ('requests', MAX_CONTENT_CALLS)):
        summary = coverage[name]
        protocol.fields(summary, ('records', 'omittedRecords'))
        require(uint(summary['records']) and summary['records'] <= limit and uint(summary['omittedRecords']),
                'Invalid retained checkpoint model coverage.')
    receipts, requests = coverage['receipts'], coverage['requests']
    main = coverage['main']
    model_calls = receipts['records'] + receipts['omittedRecords']
    other_positions = 1 if source['resumedWorker'] else 2
    require((receipts['omittedRecords'] == 0 or receipts['records'] == MAX_RECEIPTS)
            and model_calls == requests['records'] + requests['omittedRecords']
            and model_calls <= main['sourceLastSeq'] - main['firstSequenceExclusive'] - other_positions,
            'Invalid retained checkpoint model omission counts.')
    links = source['cases']
    require(isinstance(links, dict) and links.keys() == set(case_ids) and 0 < len(links) <= MAX_CONTENT_CALLS
            and all(len(links) <= coverage[name]['records'] for name in ('main', 'receipts', 'requests')),
            'Invalid or incomplete checkpoint case links.')
    seen, attempts = set(), set()
    for case, link in links.items():
        protocol.identifier(case)
        protocol.fields(link, (*LINK_PINS, 'eventSeq', 'frameDepth', 'slot', 'modelCallOrdinal',
                               'sourceCaseId', 'sourceCallFailed', 'sourceFinishReason', 'sourceResponseSha256'))
        seq, response = link['eventSeq'], link['sourceResponseSha256']
        attempt = (link['attemptContextSha256'], link['modelCallOrdinal'])
        require(all(is_digest(link[key]) for key in LINK_PINS) and uint(seq) and seq not in seen
                and main['firstSequenceExclusive'] < seq <= main['sourceLastSeq']
                and uint(link['frameDepth'], 32) and link['frameDepth'] > 0
                and uint(link['modelCallOrdinal']) and link['modelCallOrdinal'] > 0 and attempt not in attempts
                and link['slot'] in ('coder', 'reasoner') and slot in (None, link['slot'])
                and model['slotSha256'] == digest(link['slot']) and model['modelSha256'] == link['recordedModelSha256']
                and link['sourceCaseId'] == (None if source['sourceCasePackSha256'] is None else case)
                and type(link['sourceCallFailed']) is bool and link['sourceFinishReason'] in FINISHES
                and link['sourceCallFailed'] == (link['sourceFinishReason'] is None) == (response is None)
                and (response is None or is_digest(response)), 'Invalid retained checkpoint call attribution or outcome.')
        seen.add(seq)
        attempts.add(attempt)
