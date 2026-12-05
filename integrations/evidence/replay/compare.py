#!/usr/bin/env python3
"""Compare two local GGUF probes on the same verified native application requests."""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import struct
import subprocess
import sys
import tarfile
import tempfile
import time

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import protocol  # noqa: E402
from run_evidence import (  # noqa: E402
    MAX_CAPTURE_FILE, MAX_JOURNAL, EvidenceError, coverage, digest, document,
    is_digest, local_file, read_capture_bytes, require, uint,
)
from run_metrics import context_key  # noqa: E402

FORMAT = 'trollm.replay-requests.v1'
MAX_CASES = 64
MAX_INPUT = 1024 * 1024
MAX_FLOW = 16 * 1024 * 1024
MAX_MODEL = 32 * 1024 * 1024 * 1024
MAX_OUTPUT = 128 * 1024
PROBE_METRICS = {'loadMs', 'executorCallMs', 'inputTokens', 'outputTokens', 'prepareMs',
                 'prefillMs', 'generationMs', 'firstSampledTokenMs', 'peakRssBytes', 'weightVerifyMs'}
RESPONDED = {'stop', 'length', 'timeout', 'grammar_reject'}
FINISHES = RESPONDED | {'load_error', 'generate_error'}
ROUTED_MODES = ('flow-route', 'tool-or-route')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def bounded(path, maximum):
    with local_file(path, maximum) as stream:
        raw = stream.read(maximum + 1)
    require(len(raw) <= maximum, 'Replay input exceeds its byte limit.')
    return raw


YAML_BOOL = 'tag:yaml.org,2002:bool'


class BundleLoader(yaml.SafeLoader):
    # Match the native YAML 1.2 boolean spellings for this reader only.
    yaml_implicit_resolvers = {
        initial: [rule for rule in rules if rule[0] != YAML_BOOL]
        for initial, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }

    def construct_mapping(self, node, deep=False):
        require(isinstance(node, yaml.MappingNode)
                and all(key.tag != 'tag:yaml.org,2002:merge' for key, _ in node.value),
                'Invalid or merged flow YAML mapping.')
        mapping = super().construct_mapping(node, deep)
        require(len(mapping) == len(node.value), 'Duplicate flow YAML field.')
        return mapping


BundleLoader.add_implicit_resolver(YAML_BOOL, re.compile(r'^(?:true|True|TRUE|false|False|FALSE)$'), 'tTfF')


class AuthoredBundleLoader(BundleLoader):
    """Preserve source spellings at the native reader's typed fields."""

    STRING = 'tag:yaml.org,2002:str'
    NULL = 'tag:yaml.org,2002:null'
    IMPLICIT_TAGS = {YAML_BOOL, NULL} | {'tag:yaml.org,2002:' + tag for tag in ('int', 'float', 'timestamp')}

    def literal(self, node, tags):
        if isinstance(node, yaml.ScalarNode) and node.tag in tags:
            return yaml.ScalarNode(self.STRING, node.value, node.start_mark, node.end_mark, node.style)
        return node

    def identifier(self, node):
        return self.literal(node, self.IMPLICIT_TAGS)

    def mapping(self, node, transform):
        if isinstance(node, yaml.MappingNode):
            entries = [transform(key, value) for key, value in node.value]
            return yaml.MappingNode(node.tag, entries, node.start_mark, node.end_mark, node.flow_style)
        return node

    def fields(self, node, **transforms):
        def entry(key, value):
            if isinstance(key, yaml.ScalarNode) and key.tag == self.STRING and key.value in transforms:
                value = transforms[key.value](value)
            return key, value
        return self.mapping(node, entry)


class PlanBundleLoader(AuthoredBundleLoader):
    def construct_document(self, node):
        node = self.fields(node, id=self.identifier, entryStep=self.identifier, nodes=self.plan_nodes)
        return super().construct_document(node)

    def plan_nodes(self, node):
        return self.mapping(node, lambda key, value: (self.identifier(key), self.plan_node(value)))

    def plan_node(self, node):
        return self.fields(node, taskRef=self.optional_identifier, routes=self.routes,
                           body=self.child, between=self.child)

    def optional_identifier(self, node):
        return self.literal(node, self.IMPLICIT_TAGS - {self.NULL})

    def child(self, node):
        return self.fields(node, flowRef=self.identifier)

    def routes(self, node):
        return self.mapping(node, lambda key, value: (self.identifier(key), value))


class RegistryBundleLoader(AuthoredBundleLoader):
    def construct_document(self, node):
        return super().construct_document(self.fields(node, tasks=self.tasks))

    def tasks(self, node):
        return self.mapping(node, lambda key, value: (self.identifier(key), value))


def read_bundle(raw, *, installation_sha=None):
    files = {}
    remaining = len(raw)
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as bundle:
        for member in bundle:
            parts = member.name.split('/')
            require(member.isfile() and member.name not in files and len(files) < 512
                    and all(part not in ('', '.', '..') for part in parts)
                    and chr(92) not in member.name and 0 <= member.size <= remaining,
                    'Invalid or duplicate flow archive member.')
            with bundle.extractfile(member) as stream:
                files[member.name] = stream.read(member.size + 1)
            remaining -= member.size
            require(len(files[member.name]) == member.size, 'Incomplete flow archive member.')
    original_manifest = files.pop('manifest.json')
    require(installation_sha is None or sha(original_manifest) == installation_sha,
            'Flow bundle does not match the worker’s exact installation manifest.')
    manifest = document(original_manifest)
    protocol.fields(manifest, ('format', 'entryFlow', 'taskRegistry', 'files'))
    require(manifest['format'] == 'trollm.flow-bundle.v1' and isinstance(manifest['files'], list),
            'Invalid flow bundle manifest.')
    pins = {}
    for item in manifest['files']:
        protocol.fields(item, ('path', 'sha256'))
        path, checksum = item['path'], item['sha256']
        require(path in files and path not in pins and checksum == sha(files[path]),
                'Flow bundle manifest digest mismatch.')
        pins[path] = checksum
    entry, registry = manifest['entryFlow'], manifest['taskRegistry']
    require(pins.keys() == files.keys() and entry in pins and registry in pins,
            'Flow bundle manifest does not describe its files.')
    plans = {checksum: yaml.load(files[path], Loader=PlanBundleLoader) for path, checksum in pins.items()
             if path.endswith('.flow.yaml')}
    tasks = yaml.load(files[registry], Loader=RegistryBundleLoader)
    require(pins[entry] in plans and tasks['schemaVersion'] == 'ledger.task-registry.v1',
            'Invalid entry plan or task registry.')
    root = plans[pins[entry]]
    setup = None
    if reference := root.get('setup'):
        protocol.fields(reference, ('path', 'sha256'))
        require(isinstance(reference['path'], str), 'Invalid root setup path.')
        setup_path = str(PurePosixPath(entry).parent / reference['path'])
        require(setup_path in files and pins[setup_path] == reference['sha256'],
                'Root setup is not a checksum-pinned bundle member.')
        setup = document(files[setup_path])
        require(setup.get('format') == 'trollm.flow-setup.v1', 'Unsupported verified setup format.')
    require(root.get('setup') is None or setup is not None, 'Invalid root setup reference.')
    require(all(plan.get('setup') is None for key, plan in plans.items() if key != pins[entry]),
            'Child-specific setup is outside the replay contract.')
    root_contract = dict(root, setup=setup, replayRegistryPath=registry, replayBundleMembers=pins.keys())
    return pins[entry], plans, pins[registry], tasks['tasks'], entry, pins, root_contract


def reasoner_contract(_case, event, task, _node, _root, _request):
    require(event.get('slot') == 'reasoner'
            and task.get('model') == 'reasoner' and task.get('tools', []) == []
            and task.get('toolArguments') is None,
            'Selected event is not an attributable tool-free reasoner call.')


def source_requests(queries, selections, journal, capture_file, flow_file, flow_sha):
    return verified_source_requests(queries, selections, journal, capture_file, flow_file, flow_sha, reasoner_contract,
                                    task_description='tool-free reasoner call')


def reviewed_selection(queries, selections):
    raw_selection = bounded(selections, MAX_INPUT)
    mapping = document(raw_selection)
    protocol.fields(mapping, ('format', 'cases'))
    require(mapping['format'] == FORMAT and isinstance(mapping['cases'], list)
            and len(mapping['cases']) == len(queries), 'Invalid replay request selection.')
    selection = {}
    for item in mapping['cases']:
        protocol.fields(item, ('caseId', 'eventSeq'))
        case_id, seq = item['caseId'], item['eventSeq']
        protocol.identifier(case_id)
        require(case_id in queries and case_id not in selection
                and uint(seq) and seq > 0 and seq not in selection.values(),
                'Invalid or duplicate selected case or event sequence.')
        selection[case_id] = seq
    return selection, sha(raw_selection)


def verified_source_requests(queries, selections, journal, capture_file, flow_file, flow_sha, check_task,
                             *, task_description='model task'):
    selection, selection_sha = reviewed_selection(queries, selections)
    raw_flow = bounded(flow_file, MAX_FLOW)
    require(is_digest(flow_sha) and sha(raw_flow) == flow_sha, 'Flow bundle digest mismatch.')
    raw_journal = bounded(journal, MAX_JOURNAL)
    raw_capture = bounded(capture_file, MAX_CAPTURE_FILE)
    capture_info = read_capture_bytes(raw_capture)
    verified = coverage(io.BytesIO(raw_journal), capture_info)
    require(verified['verifiedRequests'] == verified['suppliedCases'],
            'Capture contains requests without full native receipts.')
    capture = document(raw_capture)
    lookup = {case['eventSeq']: case['request'] for case in capture['calls']}
    entry_sha, plans, registry_sha, tasks, entry, pins, root_contract = read_bundle(raw_flow)
    journal_plans, model_events = {}, {}
    wanted = set(selection.values())
    for line in io.BytesIO(raw_journal):
        if not line.strip():
            continue
        event = document(line)
        kind, plan_id = event['type'], event.get('plan')
        if kind == 'run_started':
            require(event.get('sha256') == entry_sha and plan_id == plans[entry_sha]['id'],
                    'Journal entry plan differs from the pinned bundle.')
        if kind == 'plan_loaded':
            checksum = event.get('sha256')
            require(checksum in plans and plans[checksum]['id'] == plan_id,
                    'A journaled plan differs from the pinned bundle.')
            require(journal_plans.setdefault(plan_id, checksum) == checksum,
                    'A journaled plan ID has conflicting revisions.')
        if event['seq'] in wanted:
            ctx = event.get('attemptContext')
            require(context_key(ctx) is not None and isinstance(ctx.get('plan'), str)
                    and isinstance(ctx.get('node'), str) and ctx['node'] == event.get('node')
                    and uint(ctx.get('frameDepth'), 32)
                    and ctx['frameDepth'] > 0 and ctx['plan'] in journal_plans,
                    'Selected request does not match a loaded plan frame.')
            model_events[event['seq']] = (event, journal_plans[ctx['plan']])
    require(entry_sha in journal_plans.values(), 'Journal has no verified entry plan.')
    selected = {}
    frames = None
    for case_id, seq in selection.items():
        require(seq in lookup and seq in model_events, 'Selected request absent from capture or journal.')
        event, plan_sha = model_events[seq]
        name = event.get('taskRef')
        node = plans[plan_sha]['nodes'].get(event['node'], {})
        task = tasks.get(name, {})
        require(event['type'] == 'model_call' and node.get('kind') == 'task'
                and node.get('taskRef') == name and task.get('execution', 'model') == 'model',
                f'Selected journal event is not an attributable {task_description}.')
        if task.get('completion') in ROUTED_MODES:
            if frames is None:
                frames = archive_frame_plans(entry, plans, pins)
            ctx = event['attemptContext']
            frame = frames.get(ctx['plan'])
            require(frame is not None and frame[0] == plan_sha and ctx['frameDepth'] in frame[1],
                    'Selected routed call is outside the pinned plan tree or frame depth.')
            models = plans[plan_sha].get('models')
            slot = event.get('slot')
            require(isinstance(models, dict) and slot == task.get('model') and slot in models,
                    'Selected routed call has no matching model slot in its authored frame.')
        request = lookup[seq]
        require(request['prompt'] == queries[case_id], 'Captured prompt differs from the labelled case query.')
        check_task(case_id, event, task, node, dict(root_contract, replayNodes=plans[plan_sha]['nodes']), request)
        selected[case_id] = (seq, request)
    return selected, {
        'kind': 'verified-native-application-requests',
        'archiveAssociation': 'operator-supplied-with-journal-verified-plan-digests',
        'journalSha256': sha(raw_journal),
        'captureSha256': sha(raw_capture),
        'selectionSha256': selection_sha,
        'registrySha256': registry_sha,
        'flowSha256': flow_sha,
        'planSha256s': sorted(journal_plans.values()),
        'coverage': verified,
    }


def archive_frame_plans(entry, plans, pins):
    """Resolve only pinned plan files reachable through authored child references."""
    frames, visits = {}, set()
    pending = [(entry, 1)]
    while pending:
        path, depth = pending.pop()
        if (path, depth) in visits:
            continue
        visits.add((path, depth))
        require(depth <= len(plans) and pins.get(path) in plans,
                'Selected bundle contains an invalid child plan reference.')
        checksum = pins[path]
        plan = plans[checksum]
        known_sha, depths = frames.setdefault(plan['id'], (checksum, set()))
        require(known_sha == checksum, 'Ambiguous plan ID in the selected installation.')
        depths.add(depth)
        for node in plan['nodes'].values():
            for name in ('body', 'between'):
                if scope := node.get(name):
                    require(node.get('kind') == 'foreach',
                            'A child plan reference requires an authored foreach node.')
                    reference = scope['flowRef']
                    protocol.identifier(reference)
                    child = str(PurePosixPath(path).parent / (reference + '.flow.yaml'))
                    child_plan = plans.get(pins.get(child))
                    require(child_plan is not None and child_plan['id'] == reference,
                            'Selected bundle contains an invalid child plan reference.')
                    pending.append((child, depth + 1))
    return frames


def installed_case_map(root, manifest):
    """Read the case labels the app used when writing this installation's worker archive."""
    evaluation = (root.get('setup') or {}).get('diagnosticEvaluation')
    if evaluation is None:
        require(manifest['casePackSha256'] is None, 'Worker case pack differs from the installed setup.')
        return {}
    protocol.fields(evaluation, ('casePackSha256', 'casesByTask'))
    mapping = evaluation['casesByTask']
    require(is_digest(evaluation['casePackSha256']) and manifest['casePackSha256'] == evaluation['casePackSha256'],
            'Worker case pack differs from the installed setup.')
    require(isinstance(mapping, dict) and 0 < len(mapping) <= 32
            and set(mapping) == {node['taskRef'] for node in root['nodes'].values() if node.get('taskRef')},
            'Invalid installed diagnostic case mapping.')
    for case_id in mapping.values():
        protocol.identifier(case_id)
    require(len(set(mapping.values())) == len(mapping), 'Duplicate installed diagnostic case identifier.')
    return mapping


def installed_requests(queries, selection, identity, main_rows, calls, flow_file, flow_sha, check_task,
                       *, slot, case_pack_sha, input_only=False, checkpoint=False):
    require(case_pack_sha is None or identity['casePackSha256'] in (None, case_pack_sha),
            'The supplied case pack differs from the archive case-pack pin.' if not checkpoint else
            'The supplied case pack differs from the original checkpoint case-pack pin.')
    raw_flow = bounded(flow_file, MAX_FLOW)
    require(is_digest(flow_sha) and sha(raw_flow) == flow_sha, 'Flow bundle digest mismatch.')
    entry_sha, plans, registry_sha, tasks, entry, pins, root_contract = read_bundle(
        raw_flow, installation_sha=identity['installationSha256'])
    require(entry_sha == identity['flowSha256'], 'Archived entry-flow identity differs.')
    frames = archive_frame_plans(entry, plans, pins)
    case_map = installed_case_map(root_contract, identity) if input_only else None
    if checkpoint:
        require(set(identity['evaluationCaseIds']) == set((case_map or {}).values()),
                'Checkpoint case labels differ from the installed task mapping.')
    loaded = {}
    for row in main_rows:
        if row['redactedFields']:
            continue
        event = row['data']
        if event.get('type') in ('run_started', 'plan_loaded'):
            frame = frames.get(event.get('plan'))
            require(frame is not None and frame[0] == event.get('sha256')
                    and (event['type'] != 'run_started' or frame[0] == entry_sha),
                    'Archived plan event differs from the pinned installation.')
            if event['type'] == 'plan_loaded':
                loaded.setdefault(frame[0], event['seq'])
    selected, links = {}, {}
    for case_id, seq in selection.items():
        call = calls.get(seq)
        require(call is not None, 'Selected checkpoint call is missing, redacted or lacks a complete evidence join.'
                if checkpoint else 'Selected call is missing, failed, redacted or lacks a complete archive join.')
        event, request = call['event'], call['request']
        ctx = event['attemptContext']
        frame = frames.get(ctx['plan'])
        require(frame is not None and ctx['frameDepth'] in frame[1],
                'Selected archived call is outside the pinned plan tree or frame depth.')
        checksum = frame[0]
        if checkpoint and not identity['resumedWorker']:
            require(loaded.get(entry_sha, seq) < seq and loaded.get(checksum, seq) < seq,
                    'Selected checkpoint call lacks prior loaded-plan evidence.')
        task_ref = event['taskRef']
        if case_map is not None:
            require(call['caseId'] == case_map.get(task_ref), 'Worker case ID differs from the installed task mapping.')
        task = tasks.get(task_ref, {})
        node = plans[checksum]['nodes'].get(event['node'], {})
        require(node.get('kind') == 'task' and node.get('taskRef') == task_ref
                and task.get('execution', 'model') == 'model' and task.get('model') == slot
                and slot in plans[checksum].get('models', {}),
                'Selected event is not attributable to the authored task and model slot.')
        require(slot != 'reasoner' or request['grammarGbnf'] is None,
                'Archived tool-free reasoner call unexpectedly requests a grammar.')
        require(request['prompt'] == queries[case_id]
                and (case_pack_sha is None or identity['casePackSha256'] is None or call['caseId'] == case_id),
                'Archived prompt or reviewed case ID differs from the selected case.')
        check_task(case_id, event, task, node, dict(root_contract, replayNodes=plans[checksum]['nodes']), request)
        selected[case_id] = seq, request
        links[case_id] = {key: call[key] for key in ('eventSha256', 'requestSha256', 'recordedModelSha256')}
        links[case_id].update(eventSeq=seq, planSha256=checksum, frameDepth=ctx['frameDepth'], slot=slot,
                              attemptContextSha256=sha(protocol.canonical(ctx)),
                              modelCallOrdinal=event['modelCallOrdinal'])
        if input_only:
            links[case_id].update(sourceCaseId=call["caseId"], sourceFinishReason=event.get("finishReason"),
                                  sourceCallFailed=event["failed"],
                                  sourceResponseSha256=(event["modelIo"]["response"] or {}).get("sha256"))
    return selected, links, entry_sha, registry_sha


def segmented_source_requests(queries, selections, manifest_file, manifest_sha, flow_file, flow_sha,
                              check_task=reasoner_contract, *, slot='reasoner', case_pack_sha=None, input_only=False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'scripts/android'))
    from verify_segment_archive import joined_calls, read_verified_archive

    require(is_digest(manifest_sha), 'An exact reviewed segmented manifest SHA-256 is required.')
    selection, selection_sha = reviewed_selection(queries, selections)
    manifest, rows, report = read_verified_archive(manifest_file, manifest_sha256=manifest_sha)
    calls = joined_calls(manifest, rows, slot, input_only=input_only)
    selected, links, entry_sha, registry_sha = installed_requests(
        queries, selection, manifest, rows.get('main', ()), calls, flow_file, flow_sha, check_task,
        slot=slot, case_pack_sha=case_pack_sha, input_only=input_only,
    )
    provenance = {
        'kind': 'verified-android-worker-projections', 'archiveAssociation': 'exact-reviewed-worker-manifest-and-installation',
        'segmentManifestSha256': manifest_sha, 'runId': manifest['runId'], 'workerId': manifest['workerId'],
        'installationSha256': manifest['installationSha256'], 'entryFlowSha256': entry_sha,
        'selectionSha256': selection_sha, 'registrySha256': registry_sha, 'flowSha256': flow_sha,
        'scope': manifest['workerState'], 'coverage': report['streams'], 'calls': links,
    }
    if input_only:
        provenance["sourceCasePackSha256"] = manifest.get("casePackSha256")
    return selected, provenance


def replay_input(args, queries, check_task=reasoner_contract, *, slot='reasoner', case_pack_sha=None):
    worker_sources = getattr(args, 'worker_sources', None)
    if worker_sources is not None:
        from replay.worker_sources import selected_worker_requests
        require(case_pack_sha is not None and all(
            getattr(args, k, None) is None for k in (
                'requests', 'journal', 'capture', 'segments', 'segments_sha256', 'checkpoint', 'checkpoint_sha256')),
            'Worker selections supply their own case map and cannot be combined with another replay source.')
        return selected_worker_requests(queries, case_pack_sha, worker_sources, args.flow, args.flow_sha256,
                                        check_task, slot=slot)
    require(args.requests is not None, 'Supply the reviewed case selection.')
    segments = getattr(args, 'segments', None)
    pin = getattr(args, 'segments_sha256', None)
    checkpoint = getattr(args, 'checkpoint', None)
    checkpoint_pin = getattr(args, 'checkpoint_sha256', None)
    if checkpoint is not None or checkpoint_pin is not None:
        from replay.checkpoint import checkpoint_source_requests

        require(checkpoint is not None and is_digest(checkpoint_pin)
                and all(value is None for value in (segments, pin, args.journal, args.capture)),
                'Choose one replay source and supply the exact reviewed checkpoint SHA-256.')
        return checkpoint_source_requests(
            queries, args.requests, checkpoint, checkpoint_pin, args.flow, args.flow_sha256, check_task,
            slot=slot, case_pack_sha=case_pack_sha,
        )
    if segments is not None or pin is not None:
        require(segments is not None and is_digest(pin) and args.journal is None and args.capture is None,
                'Choose pinned segments or original journal and capture files.')
        return segmented_source_requests(
            queries, args.requests, segments, pin, args.flow, args.flow_sha256, check_task,
            slot=slot, case_pack_sha=case_pack_sha,
        )
    require(args.journal is not None and args.capture is not None,
            'Both the original main journal and model capture are required.')
    return verified_source_requests(queries, args.requests, args.journal, args.capture, args.flow, args.flow_sha256,
                                    check_task, task_description='tool-free reasoner call' if slot == 'reasoner' else 'coder call')


def add_replay_input_arguments(parser):
    parser.add_argument('--worker-sources', type=Path, help='reviewed selections from multiple original Android workers')
    parser.add_argument('--journal', type=Path, help='original main journal, paired with --capture')
    parser.add_argument('--capture', type=Path, help='original model capture, paired with --journal')
    parser.add_argument('--segments', type=Path, help='reviewed segmented worker manifest beside its parts')
    parser.add_argument('--segments-sha256', help='reviewed SHA-256 of the exact manifest bytes')
    parser.add_argument('--checkpoint', type=Path, help='reviewed Android content checkpoint')
    parser.add_argument('--checkpoint-sha256', help='reviewed SHA-256 of the exact checkpoint bytes')


def file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def check_file(path, stream, identity):
    require(file_identity(os.fstat(stream.fileno())) == identity
            and file_identity(path.lstat()) == identity, 'A pinned input changed during replay.')


def pinned_file(stack, path, maximum):
    path = Path(path).absolute()
    stream = stack.enter_context(local_file(path, maximum))
    identity = file_identity(os.fstat(stream.fileno()))
    started = time.monotonic_ns()
    checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    elapsed = (time.monotonic_ns() - started) // 1_000_000
    check_file(path, stream, identity)
    return path, stream, identity, checksum, elapsed


def check_probe_output(raw):
    value = document(raw)
    protocol.fields(value, ('finish', 'response', 'runtime', 'metrics'))
    finish, metrics = value['finish'], value['metrics']
    require(finish in FINISHES and value['runtime'] in ('llama.cpp', 'llama.cpp-bitnet'),
            'Unknown probe finish or runtime.')
    if finish in RESPONDED:
        protocol.case_text(value['response'], empty=True)
    else:
        require(value['response'] is None, 'Unexpected error response.')
    require(isinstance(metrics, dict) and metrics.keys() <= PROBE_METRICS
            and all(uint(v) for v in metrics.values()), 'Invalid probe measurement.')
    return value


def invoke(probe_fd, model_fd, request, settings, watchdog):
    def fault(finish):
        return dict(finish=finish, response=None, runtime=None, metrics={})

    raw = protocol.canonical(dict(request=request, settings=settings))
    with tempfile.TemporaryFile() as stdin:
        stdin.write(raw)
        stdin.seek(0)
        deadline = time.monotonic() + watchdog
        try:
            child = subprocess.Popen([f'/proc/self/fd/{probe_fd}', f'/proc/self/fd/{model_fd}'],
                                     stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     pass_fds=(probe_fd, model_fd))
        except OSError:
            return fault('launch_error')
        with child:
            try:
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while len(output) <= MAX_OUTPUT:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            return fault('watchdog_timeout')
                        chunk = os.read(child.stdout.fileno(), MAX_OUTPUT + 1 - len(output))
                        if not chunk:
                            break
                        output.extend(chunk)
                if len(output) > MAX_OUTPUT:
                    return fault('invalid_probe_output')
                if child.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                    return fault('process_error')
                try:
                    return check_probe_output(output)
                except (ValueError, TypeError, KeyError, RecursionError):
                    return fault('invalid_probe_output')
            except subprocess.TimeoutExpired:
                return fault('watchdog_timeout')
            except OSError:
                return fault('process_error')
            finally:
                if child.poll() is None:
                    child.kill()


def observations(data, trial, source, seq, settings):
    finish, response, runtime, metrics = (data[key] for key in ('finish', 'response', 'runtime', 'metrics'))
    base = dict(format=protocol.FORMAT, source=source, trial=trial)
    if seq is not None:
        base['event'] = dict(stream='main', seq=seq)
    if finish == 'stop':
        semantic = dict(outcome='response', response=response)
    elif finish in ('timeout', 'watchdog_timeout'):
        semantic = dict(outcome='timeout')
    else:
        semantic = dict(outcome='error')
    return [
        dict(base, id=trial['id'] + '-semantic', axis='semanticQuality', data=semantic),
        dict(base, id=trial['id'] + '-fitness', axis='deviceFitness',
             data=dict(device=None, model=trial['candidate'], runtime=runtime, precision=None,
                       contextTokens=settings['contextTokens'], requestedCompute=None, toolVersions={},
                       method='fresh native host process', state='cold', metrics=metrics)),
    ]


def candidate_files(stack, specification, settings, watchdog):
    name, model_path, expected, probe_path, revision = specification
    protocol.identifier(name)
    protocol.label(revision)
    require(is_digest(expected), 'Invalid model digest.')
    model = pinned_file(stack, model_path, MAX_MODEL)
    _, weights, identity, actual, weight_ms = model
    weights.seek(0)
    require(expected == actual and weights.read(4) == b'GGUF', 'Model pin or GGUF header mismatch.')
    probe = pinned_file(stack, probe_path, 256 * 1024 * 1024)
    require(os.access(probe[0], os.X_OK) and identity[:2] != probe[2][:2], 'Expected an executable local probe.')
    contract = dict(settings, watchdogSeconds=watchdog, probeSha256=probe[3])
    pins = dict(modelSha256=actual, settingsSha256=sha(protocol.canonical(contract)), runtimeRevision=revision)
    return name, model, probe, pins, contract, dict(modelBytes=identity[2], weightVerifyMs=weight_ms)


rename_no_replace = protocol.rename_no_replace


def preflight_output(output):
    require(not os.path.lexists(output), 'Choose a new replay output directory.')
    # Exercise the same operation and filesystem before loading any model.
    with tempfile.TemporaryDirectory(prefix='.trollm-replay-', dir=output.parent) as scratch:
        staged = Path(scratch) / 'staged'
        staged.mkdir()
        rename_no_replace(staged, Path(scratch) / 'moved')


def write_results(output, rows, proof, partial, *, derived_pack=None):
    def write_jsonl(path, records):
        with path.open('xb') as stream:
            for row in records:
                stream.write(protocol.canonical(row) + b'\n')

    # Stage beside the destination, then publish the whole directory without
    # replacing it if another writer won the destination name.
    with tempfile.TemporaryDirectory(prefix='.trollm-replay-', dir=output.parent) as scratch:
        staged = Path(scratch) / 'results'
        staged.mkdir(mode=0o700)
        observations = staged / 'observations.jsonl'
        write_jsonl(observations, rows)
        with observations.open('rb') as evidence:
            proof = dict(proof, observationsSha256=hashlib.file_digest(evidence, 'sha256').hexdigest())
        with (staged / 'proof.json').open('x', encoding='utf-8') as stream:
            json.dump(proof, stream, ensure_ascii=True, indent=2, allow_nan=False)
            stream.write('\n')
        if derived_pack is not None:
            fd = os.open(staged / 'derived-case-pack.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(derived_pack)
        if partial:
            write_jsonl(staged / 'partial-replies.jsonl', partial)
        rename_no_replace(staged, output)


def derive_prompt_variant(pack, pack_sha, requests, source, suffix_path, suffix_sha):
    require(suffix_path is not None and is_digest(suffix_sha),
            'Supply both a prompt suffix file and its exact SHA-256.')
    raw_suffix = bounded(suffix_path, MAX_INPUT)
    require(raw_suffix and sha(raw_suffix) == suffix_sha, 'Empty prompt suffix or incorrect SHA-256.')
    try:
        suffix = raw_suffix.decode('utf-8')
    except UnicodeDecodeError as error:
        raise EvidenceError('Prompt suffix must be valid UTF-8.') from error

    cases, derived_requests, links = [], {}, {}
    for case in pack['cases']:
        case_id = case['id']
        seq, request = requests[case_id]
        query = case['query'] + suffix
        protocol.case_text(query)
        derived = dict(request, prompt=query)
        cases.append(dict(case, query=query))
        derived_requests[case_id] = (seq, derived)
        links[case_id] = dict(eventSeq=seq, originalRequestSha256=sha(protocol.canonical(request)),
                              derivedRequestSha256=sha(protocol.canonical(derived)))
    derived_pack = dict(pack, cases=cases)
    raw_pack = protocol.canonical(derived_pack)
    require(len(raw_pack) <= protocol.MAX_PACK, 'Derived case pack exceeds its byte limit.')
    derived_sha = sha(raw_pack)
    derived_source = dict(kind='derived-prompt-suffix', original=source, suffixSha256=suffix_sha,
                          suffixUtf8Bytes=len(raw_suffix), originalCasePackSha256=pack_sha,
                          derivedCasePackSha256=derived_sha, cases=links)
    return derived_pack, raw_pack, derived_requests, derived_source


HOST_SOURCE_KEYS = {
    'verified-native-application-requests': 'journalSha256',
    'verified-android-worker-projections': 'segmentManifestSha256',
    'verified-android-worker-set': 'workerSelectionSha256',
    'verified-android-worker-checkpoint': 'checkpointSha256',
}


def checkpoint_trial_pins(source, case_id, seq, request_sha):
    link = source['cases'][case_id]
    require(seq == link['eventSeq'] and request_sha == link['requestSha256'],
            'Replay trial differs from its original Android checkpoint evidence.')
    # Commit to the verified provenance and the particular call, even when
    # another source type selects identical model input bytes.
    source_case = dict(kind=source['kind'], sourceSha256=sha(protocol.canonical(source)), caseId=case_id)
    return dict(checkpointSha256=source['checkpointSha256'],
                checkpointCaseSha256=sha(protocol.canonical(source_case)), sourceEventSha256=link['eventSha256'])


def compare(args):
    require(sys.platform.startswith('linux') and Path('/proc/self/fd').is_dir(),
            'Native replay requires Linux procfs descriptor access.')
    require(len(args.candidate) == 2 and args.candidate[0][0] != args.candidate[1][0]
            and args.candidate[0][2] != args.candidate[1][2], 'Choose two different candidate IDs and model pins.')
    preflight_output(args.output)
    require(0 < args.context_tokens <= 32768 and 0 <= args.temperature <= 2 and 0 < args.top_p <= 1
            and uint(args.seed, 32) and uint(args.repeat, 32) and args.repeat > 0
            and 0 < args.watchdog_seconds <= 600, 'Invalid context, sampling, repeat or watchdog bound.')
    # Store the same numerical sampling options the probe receives as f32.
    def f32(value):
        return struct.unpack('f', struct.pack('f', value))[0]

    driver_sha = sha(Path(__file__).read_bytes())
    settings = dict(contextTokens=args.context_tokens, temperature=f32(args.temperature),
                    topP=f32(args.top_p), seed=args.seed)
    require(settings['topP'] > 0, 'Top-p is below the native sampling resolution.')
    pack, pack_sha = protocol.load_pack(args.pack)
    queries = {case['id']: case['query'] for case in pack['cases']}
    require(len(queries) <= MAX_CASES, 'Too many cases for a local replay batch.')
    requests, source = replay_input(args, queries, case_pack_sha=pack_sha)
    source_key = HOST_SOURCE_KEYS[source['kind']]
    source_name = {'journalSha256': 'Native host replay of a main journal',
                   'segmentManifestSha256': 'Native host replay of a scoped Android worker projection',
                   'workerSelectionSha256': 'Native host replay of selected Android workers',
                   'checkpointSha256': 'Native host replay of a reviewed Android worker checkpoint'}[source_key]
    suffix_path = getattr(args, 'prompt_suffix', None)
    suffix_sha = getattr(args, 'prompt_suffix_sha256', None)
    proof_format, proof_source, raw_pack = 'trollm.host-replay.v1', source, None
    if suffix_path is not None or suffix_sha is not None:
        pack, raw_pack, requests, proof_source = derive_prompt_variant(pack, pack_sha, requests, source,
                                                                      suffix_path, suffix_sha)
        pack_sha = proof_source['derivedCasePackSha256']
        proof_format = 'trollm.host-prompt-variant.v1'
        source_name = 'Native host replay with an appended suffix to verified application prompts'
    derived_source_sha = None if raw_pack is None else sha(protocol.canonical(proof_source))
    for _, request in requests.values():
        require(len(protocol.canonical(dict(request=request, settings=settings))) <= MAX_INPUT,
                'Selected application request exceeds the probe input limit.')
    rows, trials, partial = [], [], []
    with ExitStack() as stack:
        candidates = [candidate_files(stack, spec, settings, args.watchdog_seconds) for spec in args.candidate]
        for index, case in enumerate(pack['cases']):
            case_id = case['id']
            seq, request = requests[case_id]
            request_sha = sha(protocol.canonical(request))
            source_pins = {source_key: source[source_key]}
            event_source = source[source_key]
            checkpoint_pins = {}
            if source_key == 'workerSelectionSha256':
                link = source['cases'][case_id]
                event_source = link['segmentManifestSha256']
                source_pins.update(sourceManifestSha256=event_source, sourceEventSha256=link['eventSha256'])
            elif source_key == 'checkpointSha256':
                original_request_sha = (request_sha if derived_source_sha is None else
                                        proof_source['cases'][case_id]['originalRequestSha256'])
                checkpoint_pins = checkpoint_trial_pins(source, case_id, seq, original_request_sha)
                source_pins.update(checkpoint_pins)
                event_source = checkpoint_pins['checkpointCaseSha256']
            order = candidates if (index + args.repeat) % 2 == 1 else reversed(candidates)
            for name, model, probe, pins, contract, initial_metrics in order:
                for item in (model, probe):
                    check_file(*item[:3])
                started = time.monotonic_ns()
                data = invoke(probe[1].fileno(), model[1].fileno(), request, settings, args.watchdog_seconds)
                wall_ms = (time.monotonic_ns() - started) // 1_000_000
                for item in (model, probe):
                    check_file(*item[:3])
                trial = dict(caseId=case_id, casePackSha256=pack_sha, candidate=name,
                             repeat=args.repeat, **pins)
                if derived_source_sha is None:
                    trial['flowSha256'] = args.flow_sha256
                keyed = dict(trial, **source_pins, eventSeq=seq, requestSha256=request_sha)
                if derived_source_sha is not None:
                    keyed['derivedSourceSha256'] = derived_source_sha
                trial['id'] = 'replay-' + sha(protocol.canonical(keyed))
                # Weight verification happens once per candidate, outside every trial.
                data['metrics']['modelBytes'] = initial_metrics['modelBytes']
                evidence_source = dict(kind='host', name=source_name,
                                       revision=pins['runtimeRevision'], sha256=derived_source_sha or event_source)
                event_seq = seq if derived_source_sha is None else None
                rows.extend(observations(data, trial, evidence_source, event_seq, settings))
                if args.progress:
                    print(f'Completed {len(trials) + 1}/{2 * len(queries)} trials.', file=sys.stderr, flush=True)
                response = data['response']
                if args.retain_partial and data['finish'] != 'stop' and response is not None:
                    partial.append(dict(trialId=trial['id'], finish=data['finish'], response=response))
                event_field = 'eventSeq' if event_seq is not None else 'sourceEventSeq'
                trials.append(dict(id=trial['id'], candidate=name, caseId=case_id, **{event_field: seq},
                                   **checkpoint_pins,
                                   requestSha256=request_sha, finish=data['finish'], wallMs=wall_ms,
                                   maxTokens=request['maxTokens'], maxDuration=request['maxDuration'],
                                   grammarSha256=None if request['grammarGbnf'] is None else digest(request['grammarGbnf']),
                                   stopSha256=[digest(stop) for stop in request['stop']],
                                   responseSha256=None if response is None else digest(response),
                                   responseUtf8Bytes=None if response is None else len(response.encode('utf-8'))))
        for _, model, probe, _, _, _ in candidates:
            for path, stream, identity, checksum, _ in (model, probe):
                stream.seek(0)
                require(hashlib.file_digest(stream, 'sha256').hexdigest() == checksum,
                        'A pinned input digest changed during replay.')
                check_file(path, stream, identity)
    for row in rows:
        protocol.validate_record(row, queries.keys(), pack_sha)
    candidate_names = [candidate[0] for candidate in candidates]
    attempted = protocol.report(pack, rows, candidate_names)
    host = dict(system=os.uname().sysname, architecture=os.uname().machine,
                logicalCpusInAffinity=len(os.sched_getaffinity(0)))
    proof = dict(format=proof_format, casePackSha256=pack_sha, repeat=args.repeat, source=proof_source,
                 host=host, driverSha256=driver_sha,
                 candidates={name: dict(settings=contract, **pins, **initial) for
                             name, _, _, pins, contract, initial in candidates},
                 finishCounts=dict(Counter(row['finish'] for row in trials)), trials=trials, report=attempted)
    write_results(args.output, rows, proof, partial, derived_pack=raw_pack)
    return dict(trials=len(trials), finishCounts=proof['finishCounts'])


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     epilog='Each invocation compares two candidates under one prompt condition.')
    parser.add_argument('--requests', type=Path, help='Reviewed case-to-event map for one source')
    for flag in ('pack', 'flow', 'output'):
        parser.add_argument('--' + flag, required=True, type=Path)
    add_replay_input_arguments(parser)
    parser.add_argument('--flow-sha256', required=True)
    parser.add_argument('--candidate', action='append', nargs=5, required=True,
                        metavar=('ID', 'GGUF', 'SHA256', 'PROBE', 'REVISION'))
    parser.add_argument('--context-tokens', type=int, default=2048)
    parser.add_argument('--temperature', type=float, default=0.0)
    parser.add_argument('--top-p', type=float, default=1.0)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--watchdog-seconds', type=int, default=150)
    parser.add_argument('--prompt-suffix', type=Path,
                        help='append a pinned UTF-8 file for both candidates in one derived comparison')
    parser.add_argument('--prompt-suffix-sha256', help='exact SHA-256 of the prompt suffix file')
    parser.add_argument('--progress', action='store_true')
    parser.add_argument('--retain-partial', action='store_true', help='retain private unscored native reply text')
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args), sort_keys=True))
    except EvidenceError as error:
        print(f'Native replay failed: {error}', file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, tarfile.TarError, yaml.YAMLError):
        print('Native replay failed: invalid or unreadable local input.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
