#!/usr/bin/env python3
"""Build the tool-free disambiguation fixture from the eight authored queries."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[3] / 'scripts' / 'android'))
from bundle_paths import pack_bundle
sys.path.insert(0, str(HERE.parents[1]))
import protocol


DEFAULT_REQUEST_BOUNDS = (64, 120)


def android_case_task(index):
    return f"case-{index + 1:03}"


def build(pack, *, android_candidate=None, pack_sha=None, phone_model=None, bounds=None, continue_on_case_error=False):
    def encoded(value):
        return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode('utf-8')

    cases = pack['cases']
    nodes, tasks, files = {}, {}, {}
    android = android_candidate is not None
    if android and (not 1 <= len(cases) <= 32 or pack_sha is None):
        raise ValueError("Android candidates require a reviewed case pack with at most 32 cases")
    keys = [android_case_task(index) if android else case["id"] for index, case in enumerate(cases)]
    for index, case in enumerate(cases):
        key = keys[index]
        name = f'prompts/{key}.md'
        # Only the query enters the bundle. Independent reference answers stay with the scorer.
        if '{{' in case['query']:
            raise ValueError("A reviewed literal query contains a native template binding.")
        files[name] = case['query'].encode('utf-8')
        tokens, seconds = bounds[case['id']] if bounds else DEFAULT_REQUEST_BOUNDS
        tasks[key] = dict(model='reasoner', prompt=name, tools=[], maxOutputTokens=tokens, generationTimeoutS=seconds,
                          loop={'maxSteps': 1}, outputContract={'outputs': {'advice': {'from': 'model', 'type': 'prose'}}})
        target = keys[index + 1] if index + 1 < len(cases) else 'done'
        nodes[key] = dict(kind='task', taskRef=key, onVerified=target)
        if continue_on_case_error:
            # Every evaluation prompt is independent. The scorer reads the actual model receipt.
            nodes[key]['onError'] = {'retry': 0, 'then': target}
    nodes['done'] = dict(kind='end', outcome='succeeded')
    flow_id = f'android-evaluation-{android_candidate}' if android else 'tool-free-disambiguation'
    plan = dict(schemaVersion='ledger.execution-plan.v1', id=flow_id, version=1, entryStep=keys[0],
                nodes=nodes, models={'reasoner': {'ctx': 2048}}, mcp={'servers': [], 'policies': {}},
                onLimit='abort', limits={'maxSteps': len(cases) + 1, 'maxReasonerCalls': len(cases),
                                         'maxTokensTotal': 8192, 'timeoutS': max(1200, 150 * len(cases)), 'artifactMaxMb': 1})
    if android:
        repo = HERE.parents[3]
        if phone_model is not None:
            model = dict(phone_model)
        elif android_candidate == 'bitnet':
            model = json.loads((repo / 'flows/examples/bitnet-reasoning.setup.json').read_bytes())['models']['reasoner']
        elif android_candidate == 'qwen':
            model = json.loads((repo / 'flows/starters/text-summary/setup.json').read_bytes())['models']['coder']
        else:
            raise ValueError("Unsupported Android candidate")
        if phone_model is None:
            model.update(ctx=2048, temperature=0.0, topP=0.95)
        plan['models']['reasoner']['ctx'] = model['ctx']
        if phone_model is not None:
            plan['limits']['maxTokensTotal'] = max(8192, len(cases) * model['ctx'])
        if bounds:
            # Each saved per-call bound fits in the new graph even when tried serially.
            plan['limits']['timeoutS'] = max(plan['limits']['timeoutS'], sum(t for _, t in bounds.values()) + 60)

        setup = dict(format='trollm.flow-setup.v1', title=f"Evaluation · {model['label']}",
                     description="Run the reviewed case prompts using this pinned model. The input field is unused.",
                     input={'label': 'Optional run note'},
                     models={'reasoner': model},
                     diagnosticCapture='content',
                     diagnosticEvaluation={'casePackSha256': pack_sha,
                                           'casesByTask': dict(zip(keys, (case['id'] for case in cases)))})
        files['setup.json'] = encoded(setup)
        plan['setup'] = {'path': 'setup.json', 'sha256': hashlib.sha256(files['setup.json']).hexdigest()}
    registry = dict(schemaVersion='ledger.task-registry.v1', id=flow_id, version=1, tasks=tasks)
    if phone_model is not None:
        # Native manual installs use the entry-plan hash as their directory.
        # Bind all actual task/prompt bytes in that root as well as the setup pin.
        members = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
        members['registry'] = hashlib.sha256(encoded(registry)).hexdigest()
        if continue_on_case_error:
            members['caseErrorPolicy'] = hashlib.sha256(b'advance').hexdigest()
        flow_id = 'evaluation-' + hashlib.sha256(protocol.canonical(members)).hexdigest()
        plan['id'] = flow_id
    plan_path, registry_path = f'{flow_id}.flow.yaml', f'{flow_id}.tasks.yaml'
    for name, value in ((plan_path, plan), (registry_path, registry)):
        files[name] = encoded(value)
    return pack_bundle(files, plan_path, registry_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new .tar file')
    parser.add_argument('--cases', type=Path, default=HERE / 'cases.json',
                        help='reviewed portable case pack')
    parser.add_argument('--android-candidate', choices=('qwen', 'bitnet'),
                        help='pin a real local phone candidate and its diagnostic case joins')
    args = parser.parse_args()
    pack, digest = protocol.load_pack(args.cases)
    data = build(pack, android_candidate=args.android_candidate, pack_sha=digest)
    with args.output.open('xb') as stream:
        stream.write(data)
    if args.android_candidate:
        print(hashlib.sha256(data).hexdigest())


if __name__ == '__main__':
    main()
