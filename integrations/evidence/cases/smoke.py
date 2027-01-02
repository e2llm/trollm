#!/usr/bin/env python3
"""Exercise approved local binaries, the shared scorer and CI report together."""

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from cases import adapters  # noqa: E402
from protocol import write_new_private_directory  # noqa: E402


def check(value, message):
    if not value:
        raise SystemExit(message)


def sources(root):
    return {path.name: hashlib.sha256(path.read_bytes()).digest() for path in root.iterdir()}


def vary_second_lookup(fixtures):
    cases = fixtures['cases']
    common = cases['hidden-a']['rules'][0]
    for key in ('hidden-a', 'hidden-b'):
        cases[key]['rules'].insert(0, deepcopy(common))
    change = cases['hidden-b']['change']
    change['path'] = change['path'].replace('/rules/0/', '/rules/1/')


def unused_lookup(engine, root, bundle, output):
    fixtures = json.loads((root / 'fixtures.json').read_bytes())
    vary_second_lookup(fixtures)
    path = output / 'unused.json'
    path.write_text(json.dumps(fixtures), encoding='utf-8')
    result = subprocess.run([sys.executable, HERE / 'runner.py', 'simulate', root / 'cases.jsonl',
                             '--fixtures', path, '--bundle', bundle, '--engine', engine],
                            stdout=subprocess.PIPE, timeout=200, check=False)
    report = json.loads(result.stdout)
    changed = next(r for r in report['trials'] if r['id'] == 'hidden-b')
    check(result.returncode == 3 and report['summary']['missing'] == 1
          and report['summary']['passed'] == 4 and changed['status'] == 'missing'
          and changed['firstDifference']['kind'] == 'coverage'
          and [s['ruleIndex'] for s in changed['steps'] if 'ruleIndex' in s] == [0],
          'A change to an unused second observation must remain unscored.')


def pack_and_check(packer, engine, flow, output):
    root = HERE / 'examples' / flow
    before = sources(root)
    bundle = output / (flow + '.tar')
    archive = subprocess.run([packer, '--source', root, '--entry', flow + '.flow.yaml',
                              '--tasks', flow + '.tasks.yaml', '--output', bundle],
                             stdout=subprocess.DEVNULL, timeout=30, check=False)
    check(archive.returncode == 0, 'Flow packaging failed.')
    pin = hashlib.sha256(bundle.read_bytes()).hexdigest()
    junit = output / (flow + '.xml')
    metrics = output / (flow + '.metrics.json')
    result = subprocess.run([sys.executable, HERE / 'runner.py', 'simulate', root / 'cases.jsonl',
                             '--fixtures', root / 'fixtures.json', '--bundle', bundle,
                             '--engine', engine, '--repeat', '2', '--junit', junit, '--metrics', metrics],
                            stdout=subprocess.PIPE, timeout=200, check=False)
    report = json.loads(result.stdout)
    summary = report['summary']
    # Only the checked-in synthetic IDs and failure locations belong in CI logs.
    for row in report['trials']:
        if row['status'] != 'passed':
            print(json.dumps(dict(example=flow, id=row['id'], repeat=row['repeat'], status=row['status'],
                                  firstDifference=row['firstDifference'])), file=sys.stderr, flush=True)
    check(not report['liveToolCalls'] and not report['inferenceCalls'], 'Unexpected live operation.')
    check(report['pins']['flowSha256'] == pin == hashlib.sha256(bundle.read_bytes()).hexdigest()
          and before == sources(root), 'A source changed.')
    check(all('sample' not in row for row in report['trials']), 'Unexpected private sample.')
    grade = adapters.grade(result.stdout, hashlib.sha256(result.stdout).hexdigest())
    check(grade.projection('mlflow')['metrics'] == json.loads(metrics.read_bytes()),
          'MLflow counters differ from the local run.')
    projected = grade.projection('evalhub')
    check(all(projected['metrics'][f'{adapters.SCORER}/{key}'] == n for key, n in summary.items())
          and projected['additional_info']['numExamplesEvaluated'] == len(report['trials'])
          and projected['additional_info']['modelGenerationCalls'] == projected['additional_info']['liveToolCalls'] == 0,
          'EvalHub counts differ from the local run.')
    tests = ElementTree.parse(junit).getroot()
    check(len({row.attrib['name'] for row in tests}) == summary['planned']
          and len(tests.findall('./testcase/failure')) == summary['failed']
          and len(tests.findall('./testcase/error')) == summary['missing'], 'JUnit totals differ.')
    if flow == 'lookup':
        check(result.returncode == 0 and summary['planned'] == summary['passed'] == 10,
              'A supported selection, prompt visibility check or decline failed.')
        unused_lookup(engine, root, bundle, output)
    else:
        check(result.returncode == 1 and summary['planned'] == 12 and summary['passed'] == 4
              and summary['scored'] == 8 and summary['missing'] == 4 and summary['failed'] == 4
              and summary['regressions'] == summary['blocked'] == summary['unknown'] == summary['forbidden'] == 2,
              'Queue checks did not distinguish incomplete, blocked and unsafe trials.')
        for row in report['trials']:
            if row['id'] == 'wrong':
                check(row['taskSuccess'] and row['status'] == 'failed' and row['effect'] == 'forbidden',
                      'The wrong effect must fail independently of the answer.')
    return summary, result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--packer', type=Path, required=True)
    parser.add_argument('--engine', type=Path, required=True)
    parser.add_argument('--reports', type=Path, metavar='NEW_DIRECTORY',
                        help='Keep both verified example reports without private samples for Desktop History.')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as output:
        checked = {flow: pack_and_check(args.packer.resolve(), args.engine.resolve(), flow, Path(output))
                   for flow in ('lookup', 'queue')}
    if args.reports is not None:
        try:
            write_new_private_directory(args.reports, {flow + '.json': raw for flow, (_, raw) in checked.items()})
        except OSError:
            parser.error('Choose a new reports directory under a writable parent.')
    print(json.dumps({flow: summary for flow, (summary, _) in checked.items()}, sort_keys=True))


if __name__ == '__main__':
    main()
