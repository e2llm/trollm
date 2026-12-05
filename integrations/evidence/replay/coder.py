#!/usr/bin/env python3
"""Replay verified coder requests without dispatching tools or replaying side effects."""

import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tarfile
import tempfile
import time

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from replay.compare import (  # noqa: E402
    EvidenceError, HOST_SOURCE_KEYS, MAX_CASES, MAX_INPUT, MAX_OUTPUT, ROUTED_MODES, bounded, candidate_files, check_file,
    checkpoint_trial_pins, invoke, is_digest, pinned_file, preflight_output, protocol, rename_no_replace, require, sha,
    add_replay_input_arguments, replay_input, uint,
)

FORMAT = 'trollm.coder-replay-cases.v1'
FIELDS = {'operation', 'left', 'right'}
CHOOSER = 'flow.choose'
CALCULATOR = 'local.calculate'
ROUTE_IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_-]{0,63}')
ENGINES = {'llamaCpp': 'llama.cpp', 'bitnet': 'llama.cpp-bitnet'}


def route_identifier(value):
    return isinstance(value, str) and ROUTE_IDENTIFIER.fullmatch(value) is not None


def load_cases(path):
    raw = bounded(path, MAX_INPUT)
    pack = protocol.document(raw)
    protocol.fields(pack, ('format', 'id', 'cases'))
    protocol.identifier(pack['id'])
    require(pack['format'] == FORMAT and isinstance(pack['cases'], list)
            and 0 < len(pack['cases']) <= MAX_CASES, 'Invalid coder label pack.')
    seen = set()
    for case in pack['cases']:
        protocol.fields(case, ('id', 'query', 'label'))
        protocol.identifier(case['id'])
        require(case['id'] not in seen, 'Duplicate coder case ID.')
        seen.add(case['id'])
        protocol.case_text(case['query'])
        label = case['label']
        require(isinstance(label, dict) and label.get('kind') in ('tool', 'prose', 'route'),
                'Unknown coder label.')
        if label['kind'] == 'prose':
            protocol.fields(label, ('kind', 'text'))
            protocol.case_text(label['text'], empty=True)
        elif label['kind'] == 'route':
            protocol.fields(label, ('kind', 'route'))
            require(route_identifier(label['route']), 'Invalid coder route label.')
        else:
            protocol.fields(label, ('kind', 'server', 'tool', 'args'))
            require(label['server'] == 'local' and label['tool'] == 'calculate' and isinstance(label['args'], dict),
                    'Only local.calculate is supported as a tool label.')
    return pack, sha(raw)


def calculator_fields(root, bindings):
    if setup := root.get('setup'):
        require(isinstance(setup, dict) and setup.get('format') == 'trollm.flow-setup.v1',
                'Coder replay needs verified root setup bindings before replay.')
        setup_input = setup.get('input') or {}
        require(isinstance(setup_input, dict), 'Invalid verified setup input.')
        setup_bindings = setup_input.get('toolArguments') or {}
        require(isinstance(setup_bindings, dict) and CALCULATOR not in setup_bindings,
                'Setup-bound calculator inputs are outside coder replay.')
    policy = ((root.get('mcp') or {}).get('policies') or {}).get(CALCULATOR, {})
    require(policy.get('class', 'read') == 'read', 'Tool replay requires an authored read.')
    require(isinstance(bindings, dict) and bindings.keys() <= {CALCULATOR}, 'Unsupported tool argument bindings.')
    rule = bindings.get(CALCULATOR, {})
    require(isinstance(rule, dict) and rule.keys() <= {'modelFields'}, 'Bound tool inputs are outside coder replay.')
    fields = rule.get('modelFields')
    require(fields is None or (isinstance(fields, list) and len(fields) == 3
                               and all(isinstance(field, str) for field in fields) and set(fields) == FIELDS),
            'Tool replay requires all calculator arguments to be model-owned.')
    return fields


def valid_transition(value, nodes, *, route=False):
    if isinstance(value, str):
        return value in nodes
    if not (isinstance(value, dict) and value.keys() <= {'status', 'reason', 'resumeAt'}
            and value.get('status') in ('paused', 'failed') and isinstance(value.get('reason', ''), str)):
        return False
    if 'resumeAt' in value:
        return (value['status'] == 'paused' and isinstance(value['resumeAt'], str)
                and value['resumeAt'] in nodes)
    return not route or value['status'] != 'paused'


def verify_bundled_prompt(prompt, root):
    # The native reader canonicalizes against the registry directory before
    # checking membership. Parents of regular archive members stand in for
    # directories without extracting any files.
    error = 'Routed task prompt is outside the verified bundle manifest.'
    registry = root['replayRegistryPath']
    members = root['replayBundleMembers']
    parts = prompt.split('/')
    require(not prompt.startswith('/') and parts[-1] not in ('', '.', '..'), error)
    resolved = registry.split('/')[:-1]
    for part in parts[:-1]:
        if part == '..':
            require(resolved, error)
            resolved.pop()
        elif part not in ('', '.'):
            resolved.append(part)
            prefix = '/'.join(resolved) + '/'
            require(any(member.startswith(prefix) for member in members), error)
    require('/'.join([*resolved, parts[-1]]) in members, error)


def verify_routed_bounds(task, request):
    for setting, limit in (('maxOutputTokens', 2048), ('generationTimeoutS', 600)):
        bound = task.get(setting)
        require(bound is None or (type(bound) is int and 1 <= bound <= limit),
                'Invalid authored routed generation bound.')
    token_cap = task.get('maxOutputTokens') or 2048
    require(0 < request['maxTokens'] <= token_cap, 'Captured routed token bound exceeds the authored task cap.')
    timeout = task.get('generationTimeoutS')
    if timeout is not None:
        duration = request['maxDuration']
        require(duration is not None and (duration['secs'], duration['nanos']) <= (timeout, 0),
                'Captured routed generation timeout exceeds the authored task cap.')


def routed_contract(task, node, root, request, completion, tools):
    grammar = request['grammarGbnf']
    require(isinstance(grammar, str) and grammar, 'Routed replay requires a captured native grammar.')
    require(node.get('kind') == 'task' and task.get('execution', 'model') == 'model'
            and isinstance(task.get('prompt'), str) and task['prompt'], 'Invalid authored routed node or task.')
    verify_bundled_prompt(task['prompt'], root)
    verify_routed_bounds(task, request)
    plan_nodes = root.get('replayNodes')
    routes = node.get('routes')
    require(isinstance(plan_nodes, dict) and isinstance(routes, dict) and 1 <= len(routes) <= 16
            and all(route_identifier(name) and valid_transition(target, plan_nodes, route=True)
                    for name, target in routes.items()), 'Invalid authored routes or route destinations.')
    loop = task.get('loop')
    require(loop is None or (isinstance(loop, dict) and loop.keys() == {'maxSteps'}
                            and type(loop['maxSteps']) is int and 1 <= loop['maxSteps'] < 2**32),
            'Invalid authored routed task loop.')
    outputs = task.get('outputContract', {})
    require(isinstance(outputs, dict) and isinstance(outputs.get('allowNoop', False), bool),
            'Invalid authored routed task output contract.')
    node_outputs = node.get('outputs')
    for bindings in (outputs.get('outputs', {}), {} if node_outputs is None else node_outputs):
        require(isinstance(bindings, dict)
                and all(isinstance(output, dict) and isinstance(output.get('fromArtifact'), str)
                        and 'from' not in output for output in bindings.values()),
                'Routed replay requires authored artifact output bindings.')
    tool_arguments = task.get('toolArguments')
    fields = None
    if completion == 'flow-route':
        require(tools == [CHOOSER] and tool_arguments is None and node.get('onVerified') is None,
                'Flow-route replay requires only flow.choose and authored route exits.')
    else:
        require(tools in ([CHOOSER, CALCULATOR], [CALCULATOR, CHOOSER])
                and valid_transition(node.get('onVerified'), plan_nodes)
                and (loop is None or loop['maxSteps'] == 1) and not outputs.get('allowNoop', False),
                'Tool-or-route replay requires one local.calculate or flow.choose call and both exit forms.')
        fields = calculator_fields(root, tool_arguments if tool_arguments is not None else {})
        require(tool_arguments is None or fields is not None, 'Invalid routed toolArguments rule.')
    return {'mode': completion, 'modelFields': fields, 'tools': tools, 'routes': sorted(routes),
            'grammarSha256': sha(grammar.encode('utf-8'))}


def coder_contract(event, task, node, root, request):
    require(event.get('slot') == 'coder' and task.get('model') == 'coder',
            'Selected journal call is not an authored coder request.')
    require(task.get('mutations') is None and task.get('resultArtifact') is None,
            'Mutating and result-artifact tasks are outside coder replay.')
    tools = task.get('tools', [])
    completion = task.get('completion', 'model-prose')
    grammar = request['grammarGbnf']
    if isinstance(completion, str) and completion in ROUTED_MODES:
        # A supported routed attempt returns or fails after its first model call.
        ordinal = event.get('modelCallOrdinal')
        require(type(ordinal) is int and ordinal == 1,
                'Selected routed request must be the first model call of its task attempt.')
        return routed_contract(task, node, root, request, completion, tools)
    require(not node.get('routes'), 'Routed nodes require a supported routed completion.')
    bindings = task.get('toolArguments') or {}
    if tools == []:
        require(completion == 'model-prose' and grammar is None and not bindings,
                'Only tool-free prose without a grammar is supported.')
        return {'mode': 'prose', 'modelFields': None}
    require(tools == [CALCULATOR] and completion == 'tool-result' and grammar,
            'Tool replay supports only single-call local.calculate with a native grammar.')
    return {'mode': 'calculate', 'modelFields': calculator_fields(root, bindings)}


def classify(parser, contract, reply):
    check_file(*parser[:3])
    frame = protocol.canonical(dict(contract, reply=reply))
    require(len(frame) <= 128 * 1024, 'Coder reply exceeds the native classifier bound.')
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stdout:
        stdin.write(frame)
        stdin.seek(0)
        fd = parser[1].fileno()
        process = subprocess.run([f'/proc/self/fd/{fd}'], stdin=stdin, stdout=stdout,
                                 stderr=subprocess.DEVNULL, pass_fds=(fd,), timeout=5, check=False)
        require(process.returncode == 0 and stdout.tell() <= MAX_OUTPUT,
                'Native classifier rejected the routed contract, captured grammar, or reply.'
                if contract['mode'] in ROUTED_MODES else 'Native coder classifier failed.')
        stdout.seek(0)
        value = protocol.document(stdout.read(MAX_OUTPUT + 1))
    check_file(*parser[:3])
    if value.get('kind') == 'invalid-reply':
        protocol.fields(value, ('kind', 'reason'))
        require(value['reason'] in ('fence', 'call-count', 'ungranted-tool', 'argument-schema'),
                'Unknown native classifier refusal.')
    elif value.get('kind') == 'prose':
        protocol.fields(value, ('kind', 'text'))
        protocol.case_text(value['text'], empty=True)
    elif value.get('kind') == 'route':
        protocol.fields(value, ('kind', 'route'))
        require(contract['mode'] in ROUTED_MODES and route_identifier(value['route'])
                and value['route'] in contract['routes'], 'Unknown native classifier route.')
    else:
        protocol.fields(value, ('kind', 'server', 'tool', 'args'))
        require(value['kind'] == 'tool' and value['server'] == 'local' and value['tool'] == 'calculate'
                and isinstance(value['args'], dict), 'Unknown native classifier result.')
    return value


def validate_label(parser, contract, label):
    mode, kind = contract['mode'], label['kind']
    require((kind == 'prose' and mode == 'prose')
            or (kind == 'tool' and mode in ('calculate', 'tool-or-route'))
            or (kind == 'route' and mode in ROUTED_MODES),
            'Independent label differs from the authored task mode.')
    if kind == 'prose':
        text = label['text']
    else:
        fence = (dict(server='flow', tool='choose', args={'route': label['route']})
                 if kind == 'route' else {field: label[field] for field in ('server', 'tool', 'args')})
        text = '<tool_call>' + protocol.canonical(fence).decode() + '</tool_call>'
    require(classify(parser, contract, text) == label, 'Label fails the native reply contract.')


def outcome(parser, contract, result):
    finish = result['finish']
    if finish == 'stop':
        return classify(parser, contract, result['response'])
    if finish == 'grammar_reject':
        return {'kind': 'invalid-reply', 'reason': 'grammar-reject'}
    if finish == 'unsupported-bitnet-grammar':
        return {'kind': 'unsupported', 'reason': finish}
    if finish in ('timeout', 'watchdog_timeout'):
        return {'kind': 'timeout', 'reason': finish}
    return {'kind': 'error', 'reason': finish}


def publish(output, proof, replies, frozen):
    with tempfile.TemporaryDirectory(prefix='.trollm-coder-', dir=output.parent) as scratch:
        staged = Path(scratch) / 'results'
        staged.mkdir(mode=0o700)
        protocol.write_new_private(staged / 'proof.json', protocol.canonical(proof) + b'\n')
        protocol.write_new_private(staged / 'frozen-requests.json', frozen)
        protocol.write_new_private(staged / 'raw-replies.jsonl',
                                   b''.join(protocol.canonical(row) + b'\n' for row in replies))
        rename_no_replace(staged, output)


def compare(args):
    require(sys.platform.startswith('linux') and Path('/proc/self/fd').is_dir(),
            'Coder replay requires Linux procfs descriptors.')
    require(len(args.candidate) == 2 and args.candidate[0][0] != args.candidate[1][0]
            and args.candidate[0][2] != args.candidate[1][2], 'Select two distinct candidates and weight pins.')
    repeat = getattr(args, 'repeat', 1)
    require(uint(repeat, 32) and repeat > 0, 'Select a positive repeat identifier.')
    require(is_digest(args.classifier_sha256) and 0 < args.context_tokens <= 32768
            and 0 <= args.temperature <= 2 and 0 < args.top_p <= 1 and uint(args.seed, 32)
            and 0 < args.watchdog_seconds <= 600, 'Invalid classifier pin or generation settings.')
    preflight_output(args.output)
    pack, pack_sha = load_cases(args.pack)
    driver_sha = sha(Path(__file__).read_bytes())
    queries = {case['id']: case['query'] for case in pack['cases']}
    contracts = {}

    def select(case, event, task, node, root, request):
        contracts[case] = coder_contract(event, task, node, root, request)

    requests, source = replay_input(args, queries, select, slot='coder', case_pack_sha=pack_sha)
    input_key = HOST_SOURCE_KEYS[source['kind']]
    worker_selection = input_key == 'workerSelectionSha256'
    from_checkpoint = input_key == 'checkpointSha256'
    if input_key == 'journalSha256':
        require(source['coverage']['runStartRecords'] == 1 and source['coverage']['sequenceDiscontinuities'] == 0,
                'Coder replay requires a contiguous original main journal.')
    trial_source_key = {'journalSha256': 'sourceJournalSha256',
                        'segmentManifestSha256': 'sourceSegmentManifestSha256'}.get(input_key, input_key)
    source_key = {trial_source_key: source[input_key]}
    f32 = lambda n: struct.unpack('f', struct.pack('f', n))[0]
    settings = dict(contextTokens=args.context_tokens, temperature=f32(args.temperature),
                    topP=f32(args.top_p), seed=args.seed)
    require(settings['topP'] > 0, 'Top-p is below native resolution.')
    trials, replies = [], []
    with ExitStack() as stack:
        parser = pinned_file(stack, args.classifier, 64 * 1024 * 1024)
        require(parser[3] == args.classifier_sha256 and os.access(parser[0], os.X_OK),
                'Native classifier digest or execution mode differs.')
        for case in pack['cases']:
            validate_label(parser, contracts[case['id']], case['label'])
        candidates = []
        for spec in args.candidate:
            require(spec[5] in ENGINES, 'Unknown candidate engine.')
            candidates.append((candidate_files(stack, spec[:5], settings, args.watchdog_seconds), spec[5]))
        for index, case in enumerate(pack['cases']):
            case_id, expected = case['id'], case['label']
            seq, request = requests[case_id]
            contract = contracts[case_id]
            request_sha = sha(protocol.canonical(request))
            trial_source = source_key
            expanded_identity = worker_selection or from_checkpoint or repeat != 1 or contract['mode'] in ROUTED_MODES
            if expanded_identity:
                trial_source = dict(source_key, casePackSha256=pack_sha, classifierSha256=args.classifier_sha256,
                                    driverSha256=driver_sha, flowSha256=source['flowSha256'], repeat=repeat,
                                    contractSha256=sha(protocol.canonical(contract)))
            if worker_selection:
                link = source['cases'][case_id]
                require(request_sha == link['requestSha256'], 'Selected worker request fingerprint differs.')
                trial_source.update(sourceManifestSha256=link['segmentManifestSha256'], sourceEventSha256=link['eventSha256'],
                                    sourceCaseSha256=sha(protocol.canonical(link)))
            elif from_checkpoint:
                trial_source.update(checkpoint_trial_pins(source, case_id, seq, request_sha))
            require(len(protocol.canonical(dict(request=request, settings=settings))) <= MAX_INPUT,
                    'Selected request exceeds the probe input limit.')
            for (name, model, probe, pins, _configuration, _initial), engine in (
                    candidates if (index + repeat) % 2 == 1 else reversed(candidates)):
                for item in (model, probe):
                    check_file(*item[:3])
                started = time.monotonic_ns()
                if engine == 'bitnet' and request['grammarGbnf']:
                    result = dict(finish='unsupported-bitnet-grammar', response=None, runtime=None, metrics={})
                else:
                    result = invoke(probe[1].fileno(), model[1].fileno(), request, settings, args.watchdog_seconds)
                    require(result['runtime'] in (None, ENGINES[engine]), 'Probe runtime differs from its declared engine.')
                elapsed = (time.monotonic_ns() - started) // 1_000_000
                for item in (model, probe):
                    check_file(*item[:3])
                normalized = outcome(parser, contract, result)
                key = dict(candidate=name, caseId=case_id, eventSeq=seq, **pins, requestSha256=request_sha)
                trial_identity = dict(key, **trial_source)
                if expanded_identity:
                    trial_identity['engine'] = engine
                    key = trial_identity
                trial_id = 'coder-' + sha(protocol.canonical(trial_identity))
                raw = result['response']
                if raw is not None:
                    replies.append(dict(id=trial_id, finish=result['finish'], text=raw))
                trials.append(dict(key, id=trial_id, contract=contract, expected=expected, outcome=normalized,
                                   exact=normalized == expected, finish=result['finish'], wallMs=elapsed,
                                   grammarSha256=sha(request['grammarGbnf'].encode()) if request['grammarGbnf'] else None,
                                   stopSha256=[sha(value.encode()) for value in request['stop']],
                                   maxTokens=request['maxTokens'], maxDuration=request['maxDuration'],
                                   rawReplySha256=None if raw is None else sha(raw.encode()), metrics=result['metrics']))
        for item in [parser] + [item for (candidate, _engine) in candidates for item in candidate[1:3]]:
            path, stream, identity, checksum, _ = item
            stream.seek(0)
            require(hashlib.file_digest(stream, 'sha256').hexdigest() == checksum, 'A pinned local input changed.')
            check_file(path, stream, identity)
    summary = {}
    for (name, _model, _probe, pins, configuration, _initial), engine in candidates:
        own = [trial for trial in trials if trial['candidate'] == name]
        counts = Counter(trial['outcome']['kind'] for trial in own)
        summary[name] = dict(engine=engine, settings=configuration, **pins, selected=len(own),
                             attempted=len(own)-counts['unsupported'], exact=sum(row['exact'] for row in own),
                             outcomes=dict(counts))
    frozen = protocol.canonical({"format": "trollm.coder-frozen-requests.v1", "cases": [
        {"caseId": case_id, "eventSeq": seq, "request": request}
        for case_id, (seq, request) in requests.items()
    ]}) + b'\n'
    proof = dict(format='trollm.coder-host-replay.v1', casePackSha256=pack_sha, source=source,
                 frozenRequestsSha256=sha(frozen),
                 classifierSha256=args.classifier_sha256, driverSha256=driver_sha,
                 candidates=summary, trials=trials, toolDispatches=0,
                 host=dict(system=os.uname().sysname, architecture=os.uname().machine))
    if any('repeat' in trial for trial in trials):
        proof['repeat'] = repeat
    publish(args.output, proof, replies, frozen)
    return {'selectedCases': len(pack['cases']), 'candidates': {
        key: {k: value[k] for k in ('attempted', 'exact', 'outcomes')} for key, value in summary.items()}}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--requests', type=Path, help='reviewed case-to-event map for one source')
    for flag in ('pack', 'flow', 'classifier', 'output'):
        cli.add_argument('--'+flag, type=Path, required=True)
    add_replay_input_arguments(cli)
    cli.add_argument('--flow-sha256', required=True)
    cli.add_argument('--classifier-sha256', required=True)
    cli.add_argument('--candidate', action='append', nargs=6, required=True,
                     metavar=('ID', 'GGUF', 'SHA256', 'PROBE', 'REVISION', 'ENGINE'))
    cli.add_argument('--context-tokens', type=int, default=2048)
    cli.add_argument('--temperature', type=float, default=0.0)
    cli.add_argument('--top-p', type=float, default=1.0)
    cli.add_argument('--seed', type=int, default=42)
    cli.add_argument('--repeat', type=int, default=1, help='positive repeat identifier for this replay')
    cli.add_argument('--watchdog-seconds', type=int, default=150)
    try:
        print(protocol.canonical(compare(cli.parse_args())).decode())
    except EvidenceError as ex:
        cli.exit(1, f'Coder replay refused: {ex}\n')
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError, tarfile.TarError,
            yaml.YAMLError, subprocess.SubprocessError):
        cli.exit(1, 'Coder replay failed on a bounded local input or subprocess.\n')


if __name__ == '__main__':
    main()
