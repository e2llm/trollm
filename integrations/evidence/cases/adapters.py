#!/usr/bin/env python3
"""Project or reconcile numeric MLflow and EvalHub results for a reviewed flow-case report."""

import argparse
from collections import Counter
from dataclasses import dataclass
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from protocol import EvidenceError, canonical, fields, is_digest, require, uint, write_new_private  # noqa: E402
from release_version import read_version  # noqa: E402
from cases import datasets as data, scorer  # noqa: E402

SCORER = 'flow_case_grade_v1'
PRIMARY = f'{SCORER}/passed_of_planned'
EXAMPLES = {name: f'python3 integrations/evidence/cases/adapters.py {name} first.json --report-sha256 "$REVIEWED_SHA256"'
            for name in ('mlflow', 'evalhub')}
HELP = f"""Example: {EXAMPLES['mlflow']}
Example: {EXAMPLES['evalhub']}
Use the SHA-256 from the original runner receipt. Read a local v1 report
without private samples (up to 4 MiB). No services, credentials or environment
settings are used. Print one JSON object. Exit 0 for a valid projection or
matching readback, 2 for invalid evidence or options, 4 for a broken output
pipe, 130 for cancellation. The case result is independent of parity."""


def contributions(trials):
    """One numeric row per planned trial. Charge each pair once, to its changed member."""
    baselines = {(r['pair'], r['repeat']): r['status'] for r in trials if r['variant'] == 'baseline'}
    for row in trials:
        status = row['status']
        scored = status in ('passed', 'failed')
        previous = baselines[row['pair'], row['repeat']] if row['variant'] == 'changed' else None
        counts = dict(planned=1, scored=int(scored), missing=int(not scored),
                      regressions=int(previous == 'passed' and status == 'failed'),
                      recoveries=int(previous == 'failed' and status == 'passed'),
                      blocked=row['blocked'], forbidden=int(row['effect'] == 'forbidden'),
                      unknown=int(row['unknownEffect']))
        for key in ('passed', 'failed', 'unsupported', 'timeout', 'invalid', 'error'):
            counts[key] = int(status == key)
        for variant in ('baseline', 'changed'):
            counts[variant + 'Success'] = int(row['variant'] == variant and row['taskSuccess'] is True)
        yield counts


def totals(samples):
    counts = Counter()
    for sample in samples:
        counts.update(sample)
    return dict(counts)


def evalhub_metrics(counts):
    metrics = dict(counts, coverage=counts['scored'] / counts['planned'],
                   passed_of_planned=counts['passed'] / counts['planned'])
    if counts['scored']:
        metrics['passed_of_scored'] = counts['passed'] / counts['scored']
    return metrics


def check_snapshots(trial):
    """A returned or blocked call leaves a known state. A lost acknowledgement ends that chain."""
    previous = data.MISSING
    for step in trial['steps']:
        if step['kind'] != 'tool':
            continue
        before = step.get('beforeSha256')
        after = step.get('afterSha256', data.MISSING)
        require(is_digest(before) and (previous is data.MISSING or previous == before)
                and is_digest(step.get('effectiveArgsSha256')), 'Incomplete simulation state or argument evidence.')
        if step['effect'] == 'unknown':
            require(after is None, 'An unknown effect has no confirmed final state.')
        else:
            require(is_digest(after) and (before == after) == (step['effect'] == 'none'),
                    'The effect differs from the observed simulation state change.')
        previous = after


@dataclass(frozen=True)
class Grade:
    mode: str
    pins: dict
    samples: tuple[dict, ...]
    counts: dict

    def projection(self, provider):
        if provider == 'mlflow':
            # Same numeric fields as runner.py --metrics, plus separate identity tags.
            tags = {f'trollm.{key.removesuffix("Sha256")}_sha256': value for key, value in self.pins.items()}
            tags['trollm.measurement_source'] = f'flow-cases-{self.mode}-v1'
            return dict(tags=tags, metrics={f'trollm.cases.v1.{k}': n for k, n in self.counts.items()})
        require(provider == 'evalhub', 'Choose mlflow or evalhub.')
        metrics = {f'{SCORER}/{k}': n for k, n in evalhub_metrics(self.counts).items()}
        return dict(metrics=metrics, additional_info=dict(self.pins, mode=self.mode, modelGenerationCalls=0,
                                                         liveToolCalls=0, numExamplesEvaluated=len(self.samples)))

    def reconcile(self, provider, readback):
        expected = self.projection(provider)
        fields(readback, expected.keys())
        identity = 'tags' if provider == 'mlflow' else 'additional_info'
        require(data.same(readback[identity], expected[identity]), 'Provenance or operation counts differ.')
        actual = readback['metrics']
        fields(actual, expected['metrics'].keys())
        # Tracking systems can return integral counts as floats. Booleans are never counts.
        require(all(type(actual[key]) in (int, float) and actual[key] == n
                    for key, n in expected['metrics'].items()), 'Numeric results differ from the local grade.')


def grade(raw, report_sha256):
    require(is_digest(report_sha256) and 0 < len(raw) <= data.MAX_REPORT and data.digest(raw) == report_sha256,
            'Check the reviewed report SHA-256 and file size.')
    report = data.parse(raw)
    # Validate ordered effects, pairing, duplicates, zero calls and all local totals.
    index = scorer.indexed(report)
    pins = report['pins']
    require(pins['runnerSha256'] == data.digest((HERE / 'runner.py').read_bytes() + Path(data.__file__).read_bytes())
            and pins['scorerSha256'] == data.digest(Path(scorer.__file__).read_bytes()),
            'Use the same runner, dataset reader and scorer revision as the report.')
    trials = report['trials']
    require(all('sample' not in r for r in trials), 'Recreate the report without --private.')
    require(all(uint(r['repeat']) for r in trials), 'Expected whole trial ordinals.')
    mode = report['mode']
    if mode == 'recorded':
        success = {'passed': True, 'failed': False}
        require('source' not in report and not any(pins[k] for k in ('flowSha256', 'engineSha256', 'fixturesSha256'))
                and ('decision' not in report or pins['observationsSha256'])
                and all(r['repeat'] == 1 and r['effect'] == 'unavailable'
                        and r['taskSuccess'] is success.get(r['status']) for r in trials),
                'Recorded trial identities or decisions differ from the local contract.')
    else:
        require('source' in report and 'decision' not in report and pins['observationsSha256'] is None
                and len(trials) <= 256, 'Expected a complete simulation identity and at most 256 trials.')
        repeats = max(row['repeat'] for row in trials)
        require(len({r['id'] for r in trials}) * repeats == len(index), 'Missing trial repetition.')
        for row in trials:
            first = index[row['id'], 1]
            require(all(row.get(k) == first.get(k) for k in ('pair', 'variant', 'split', 'scenario')),
                    'Changed trial identity across repetitions.')
            check_snapshots(row)
    samples = tuple(contributions(trials))
    counts = totals(samples)
    require(data.same(counts, report['summary']), 'The adapter and local scorer disagree.')
    identities = {key: value for key, value in pins.items() if value is not None}
    identities['reportSha256'] = report_sha256
    identities['adapterSha256'] = data.digest(Path(__file__).read_bytes())
    return Grade(mode, identities, samples, counts)


def usage_example(argv):
    # Parsing failures can contain private input. Only use a known provider.
    return EXAMPLES.get(argv[0] if argv else '', EXAMPLES['mlflow'])


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f'Check required options with --help. Example: {self.example}\n')


def options(argv):
    cli = Parser(description=__doc__, epilog=HELP, allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.example = usage_example(argv)
    cli.add_argument('--version', action='version',
                     version=f'trollm flow case adapters {read_version()["versionName"]} · data v1')
    cli.add_argument('provider', choices=tuple(EXAMPLES))
    cli.add_argument('report', type=Path, help='local trollm.flow-case-report.v1 JSON')
    cli.add_argument('--report-sha256', required=True, help='independently retained exact report digest')
    action = cli.add_mutually_exclusive_group()
    action.add_argument('--output', type=Path, help='save a new private JSON file and print its receipt')
    action.add_argument('--check', type=Path, help='compare a local numeric readback (up to 64 KiB)')
    names = [value.split('=', 1)[0] for value in argv if value.startswith('--')]
    require(len(set(names)) == len(names), 'Provide each option once.')
    return cli.parse_args(argv)


def main(argv):
    example = usage_example(argv)
    try:
        args = options(argv)
        example = EXAMPLES[args.provider]
        if args.output:
            require(not os.path.lexists(args.output) and args.output.parent.is_dir(),
                    'Provide a new file in an existing directory.')
        local = grade(data.read(args.report, data.MAX_REPORT), args.report_sha256)
        receipt = dict(provider=args.provider, reportSha256=args.report_sha256,
                       caseExitCode=scorer.exit_status(local.counts))
        if args.check:
            local.reconcile(args.provider, data.parse(data.read(args.check, 64 << 10)))
            raw = canonical(dict(receipt, verified=True)) + b'\n'
        else:
            raw = canonical(local.projection(args.provider)) + b'\n'
            if args.output:
                write_new_private(args.output, raw)
                raw = canonical(dict(receipt, sha256=data.digest(raw), bytes=len(raw))) + b'\n'
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
        return 0
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 4
    except KeyboardInterrupt:
        return 130
    except EvidenceError as error:
        print(f'{error} Example: {example}', file=sys.stderr)
    except (ValueError, OSError, TypeError, KeyError, IndexError, RecursionError, OverflowError):
        print(f'Check local files, UTF-8 JSON and output paths. Example: {example}', file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
