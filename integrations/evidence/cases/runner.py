#!/usr/bin/env python3
"""Check local cases with recorded answers or the offline trollm simulation worker."""

import argparse
from contextlib import ExitStack
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from protocol import (ROOT, EvidenceError, canonical, is_digest, require, write_new_private)
from release_version import read_version
from cases import datasets as data, scorer

EXAMPLES = 'integrations/evidence/cases/examples/'
EXAMPLE = f'python3 integrations/evidence/cases/runner.py validate {EXAMPLES}camp.jsonl'
VERSION = read_version()['versionName']
HELP = f"""Example: {EXAMPLE}
Offline only. Read bounded local files. No inference or live tool requests.
JSON on stdout, except export writes JSON Lines. Named outputs must be new.
Exit 0 pass, 1 expectation failed, 2 invalid input, 3 incomplete evidence,
4 execution error or timeout, 130 cancelled."""


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **dict(kwargs, allow_abbrev=False, epilog=HELP))
        self.add_argument('--version', action='version', version=f'trollm flow cases {VERSION} · data v1')

    def error(self, message):
        self.exit(2, f'Check command name, options and required values with --help. Example: {EXAMPLE}\n')


def options(argv):
    names = [v.split('=', 1)[0] for v in argv if v.startswith('--')]
    require(len(set(names)) == len(names), 'Provide each option once.')
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    compare = commands.add_parser('compare', help='Compare two reports made with the same pack and scorer.')
    compare.add_argument('baseline', type=Path)
    compare.add_argument('candidate', type=Path)
    for name, help_text in (
        ('validate', 'Check dataset IDs, pairs and optional simulation fixtures.'),
        ('export', 'Convert text cases to Inspect, MLflow or one anonymous Camp check.'),
        ('score', 'Grade recorded JSONL answers, inline MLflow outputs or a coder decision proof.'),
        ('simulate', 'Run scripted trials against a packed flow in isolated temporary directories.'),
    ):
        sub = commands.add_parser(name, help=help_text, description=help_text)
        sub.add_argument('cases', type=Path, help='JSONL dataset or existing labelled JSON pack')
        mapping = sub.add_mutually_exclusive_group()
        mapping.add_argument('--columns', help='JSON map from Inspect names to source column names')
        mapping.add_argument('--fields', help='JSON map from MLflow inputs to structured flow field names')
        if name in ('validate', 'simulate'):
            sub.add_argument('--fixtures', type=Path, required=name == 'simulate',
                             help='trollm.flow-fixtures.v1 file covering all IDs')
        if name == 'export':
            sub.add_argument('--format', choices=['inspect', 'mlflow', 'camp'], required=True)
        if name == 'score':
            sub.add_argument('--observations', type=Path, help='id, input and response or failure status, one per line')
            sub.add_argument('--candidate', help='select a candidate from a coder proof supplied as observations')
        if name == 'simulate':
            sub.add_argument('--bundle', type=Path, required=True, help='verified .tar from trollm-pack')
            sub.add_argument('--engine', type=Path, default=ROOT / 'target/debug/examples/flow_cases',
                             help='trusted Rust simulation worker (default target/debug/examples/flow_cases)')
            sub.add_argument('--engine-sha256', help='require the worker to match this SHA-256')
            sub.add_argument('--repeat', type=int, default=1, choices=range(1, 9), help='clean trials per case (default 1)')
        if name in ('score', 'simulate'):
            sub.add_argument('--metrics', type=Path, help='also create a numeric-only JSON map for local trends')
            sub.add_argument('--junit', type=Path, help='also create a payload-free JUnit XML file')
            sub.add_argument('--private', action='store_true', help='include private examples only in a new --output file')
        if name != 'validate':
            sub.add_argument('--output', type=Path, help='write a new private file and print a receipt instead')
    return parser.parse_args(argv)


def frame(case, fixtures, pin):
    # Positive projection. Never include case ID, metadata, target, variation or assertions.
    fx = fixtures['cases'][case.id]
    encoded = canonical(dict(flowSha256=pin, input=case.projection, tools=fixtures['tools'],
                             scripted=fx['scripted'], state=fx['state'], rules=fx['rules']))
    require(len(encoded) <= 1 << 20, 'Combined trial and tool schemas exceed 1 MiB.')
    return encoded + b'\n'


def execute(worker, request, bundle, remaining):
    if remaining <= 0:
        return 'timeout', None
    with tempfile.TemporaryDirectory(prefix='trollm-cases-') as private, tempfile.TemporaryFile() as output:
        try:
            completed = subprocess.run([f'/proc/self/fd/{worker}', '--trial'], cwd=private, env={'TMPDIR': private},
                                       input=request + bundle, stdout=output, stderr=subprocess.DEVNULL,
                                       pass_fds=(worker,), timeout=min(remaining, 15), check=False)
        except subprocess.TimeoutExpired:
            return 'timeout', None
        if completed.returncode != 0 or not 0 < output.tell() <= data.MAX_FILE:
            return 'error', None
        output.seek(0)
        evidence = data.parse(output.read(data.MAX_FILE + 1))
        require(evidence['format'] == 'trollm.flow-simulation.v1' and evidence['flowSha256'] == data.digest(bundle),
                'Simulation evidence has a different bundle identity.')
        return None, evidence


def simulate(args, cases, fixtures, pins):
    from replay.compare import check_file, pinned_file
    require(sys.platform.startswith('linux') and Path('/proc/self/fd').is_dir(),
            'Scripted simulation requires a Linux host with procfs.')
    require(len(cases) * args.repeat <= 256, 'Plan at most 256 simulated trials.')
    bundle = data.read(args.bundle)
    pins['flowSha256'] = data.digest(bundle)
    for case in cases:
        frame(case, fixtures, pins['flowSha256'])
    with ExitStack() as stack:
        worker = pinned_file(stack, args.engine, 512 << 20)
        require(os.access(worker[0], os.X_OK), 'Choose the built flow_cases executable.')
        pins['engineSha256'] = worker[3]
        if args.engine_sha256 is not None:
            require(is_digest(args.engine_sha256) and worker[3] == args.engine_sha256,
                    'The simulation worker does not match the reviewed pin.')
        deadline = time.monotonic() + 180
        rows = []
        for repeat in range(1, args.repeat + 1):
            for case in cases:
                check_file(*worker[:3])
                request = frame(case, fixtures, pins['flowSha256'])
                status, evidence = execute(worker[1].fileno(), request, bundle, deadline-time.monotonic())
                if status:
                    rows.append(scorer.trial(case, repeat, args.private, status=status))
                else:
                    rows.append(scorer.simulation_trial(case, repeat, args.private, fixtures['cases'][case.id], evidence))
        check_file(*worker[:3])
    return scorer.report('simulation', rows, pins, fixtures)


def result(args):
    if args.action == 'compare':
        return scorer.compare(*(data.parse(data.read(path, data.MAX_REPORT)) for path in (args.baseline, args.candidate)))
    columns, inputs = data.mapping(args.columns), data.mapping(args.fields)
    cases, case_pin = data.dataset(args.cases, columns, inputs)
    if columns or inputs:
        case_pin = data.digest(canonical(dict(file=case_pin, columns=columns, inputs=inputs)))
    pins = dict(casesSha256=case_pin, fixturesSha256=None, flowSha256=None, observationsSha256=None,
                engineSha256=None, runnerSha256=data.digest(Path(__file__).read_bytes()+Path(data.__file__).read_bytes()),
                scorerSha256=data.digest(Path(scorer.__file__).read_bytes()))
    if args.action in ('validate', 'simulate') and args.fixtures:
        fixtures, pins['fixturesSha256'] = data.fixtures(args.fixtures, cases)
    if args.action == 'validate':
        return dict(format='trollm.flow-case-validation.v1', cases=len(cases), pairs=len(data.pairs(cases)),
                    heldOut=sum(c.metadata.get('split') == 'held-out' for c in cases), pins=pins)
    if args.action == 'export':
        return data.export(cases, args.format)
    require(not args.private or args.output, 'Use --private only with a new local --output file.')
    if args.action == 'simulate':
        report = simulate(args, cases, fixtures, pins)
        report['source'] = fixtures['source']
    else:
        if isinstance(cases[0].target, dict):
            observations, pins['observationsSha256'], decision = data.coder_proof(
                args.observations, cases, case_pin, args.candidate)
        else:
            require(args.candidate is None, 'Use --candidate only with a coder pack and classified proof.')
            observations, pins['observationsSha256'] = data.recorded(args.observations, cases)
        rows = [scorer.recorded_trial(case, observations.get(case.id), args.private) for case in cases]
        report = scorer.report('recorded', rows, pins)
        if args.candidate:
            report['decision'] = decision
    data.validate('flow-case-report', report)
    require(len(canonical(report)) < data.MAX_REPORT, 'Report exceeds 4 MiB. Use a smaller pack or omit --private.')
    return report


def main(argv):
    try:
        args = options(argv)
        output = getattr(args, 'output', None)
        junit = getattr(args, 'junit', None)
        metrics = getattr(args, 'metrics', None)
        paths = [p for p in (output, junit, metrics) if p is not None]
        require(len({p.resolve() for p in paths}) == len(paths) and
                all(not os.path.lexists(p) and p.parent.is_dir() for p in paths),
                'Specify separate new files in existing output directories.')
        value = result(args)
        raw = b''.join(canonical(row) + b'\n' for row in value) if isinstance(value, list) else canonical(value) + b'\n'
        if junit:
            write_new_private(junit, scorer.junit(value))
        if metrics:
            counters = {f'trollm.cases.v1.{k}': n for k, n in value['summary'].items()}
            write_new_private(metrics, canonical(counters) + b'\n')
        if output:
            write_new_private(output, raw)
            receipt = dict(sha256=data.digest(raw), bytes=len(raw))
            if isinstance(value, dict):
                receipt['summary'] = value['summary']
            raw = canonical(receipt) + b'\n'
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
        return scorer.exit_status(value['summary']) if args.action in ('score', 'simulate', 'compare') else 0
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 4
    except KeyboardInterrupt:
        return 130
    except EvidenceError as error:
        print(f'{error} Example: {EXAMPLE}', file=sys.stderr)
    except (ValueError, OSError, TypeError, KeyError, IndexError, RecursionError, OverflowError, subprocess.SubprocessError):
        print(f'Check local files, UTF-8 JSON, limits and output paths. Example: {EXAMPLE}', file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
