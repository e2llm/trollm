"""Offline parity and rejection checks for numeric flow-case projections."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cases import adapters, datasets as data, runner, scorer
from protocol import EvidenceError, canonical

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE / 'examples'
DIGEST = 'a' * 64
SECRET = 'private-example'


def load(report):
    raw = canonical(report) + b'\n'
    return adapters.grade(raw, data.digest(raw))


class Projection(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)
        self.report = runner.result(runner.options([
            'score', str(EXAMPLES / 'receipts.jsonl'), '--observations', str(EXAMPLES / 'answers.jsonl'),
        ]))

    def invoke(self, *args, status=0):
        result = subprocess.run([sys.executable, '-IB', HERE / 'adapters.py', *args], env={}, cwd=self.temp,
                                capture_output=True, timeout=15, check=False)
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertNotIn(SECRET.encode(), result.stdout + result.stderr)
        self.assertFalse(result.stdout if status else result.stderr)
        if status == 2 and args[0] in ('evalhub', 'mlflow'):
            self.assertIn(f'adapters.py {args[0]} first.json'.encode(), result.stderr)
        return result.stdout

    def test_cli_matches_runner_counts_and_preserves_a_failed_case_exit(self):
        report, counts = self.temp / 'first.json', self.temp / 'counts.json'
        scored = subprocess.run([sys.executable, '-IB', HERE / 'runner.py', 'score', EXAMPLES / 'receipts.jsonl',
                                 '--observations', EXAMPLES / 'answers.jsonl', '--output', report, '--metrics', counts],
                                env={}, cwd=self.temp, capture_output=True, timeout=15, check=False)
        self.assertEqual(scored.returncode, 1)
        pin = json.loads(scored.stdout)['sha256']
        for provider in ('mlflow', 'evalhub'):
            args = [provider, report, '--report-sha256', pin]
            target = self.temp / provider
            receipt = json.loads(self.invoke(*args, '--output', target))
            self.assertEqual(receipt['caseExitCode'], 1)
            raw = target.read_bytes()
            self.assertEqual(receipt['sha256'], data.digest(raw))
            self.assertEqual(target.stat().st_mode & 0o077, 0)
            self.assertEqual(self.invoke(*args), raw)
            for denied in (b'lookup-a', b'lookup-b', b'r17', b'r71', b'Find the receipt'):
                self.assertNotIn(denied, raw)
            metrics = json.loads(raw)['metrics']
            self.assertTrue(all(type(value) in (int, float) for value in metrics.values()))
            if provider == 'mlflow':
                self.assertEqual(metrics, json.loads(counts.read_bytes()))
            else:
                self.assertEqual(metrics[adapters.PRIMARY], 0.5)
                self.assertEqual(metrics['flow_case_grade_v1/regressions'], 1)
            checked = json.loads(self.invoke(*args, '--check', target))
            self.assertTrue(checked['verified'])
            self.assertEqual(checked['caseExitCode'], 1)
            self.invoke(*args, '--output', target, status=2)
            self.assertEqual(target.read_bytes(), raw)
            target.write_bytes(canonical({'payload': SECRET}))
            self.invoke(*args, '--check', target, status=2)

    def test_unknown_flags_repeated_arguments_and_invalid_files_are_redacted(self):
        self.assertIn(b'--report-sha256', self.invoke('--help'))
        self.assertIn(b'data v1', self.invoke('--version'))
        bad = self.temp / SECRET
        bad.write_text('{"text":"private-example",')
        args = ['mlflow', bad, '--report-sha256', data.digest(bad.read_bytes())]
        for extra in ([], ['--endpoint', SECRET], ['--report-sha256=' + DIGEST],
                      ['--check', bad, '--output', bad]):
            self.invoke(*args, *extra, status=2)
        self.invoke(SECRET, bad, status=2)
        self.invoke(*args[:2], status=2)
        self.invoke('evalhub', bad, status=2)
        self.invoke('evalhub', bad, '--report-sha256', data.digest(bad.read_bytes()), status=2)
        with patch.object(data, 'read', side_effect=KeyboardInterrupt):
            self.assertEqual(adapters.main([str(v) for v in args]), 130)

    def test_closed_output_pipe_and_oversized_readback(self):
        path = self.temp / 'report.json'
        path.write_bytes(canonical(self.report))
        args = ['mlflow', path, '--report-sha256', data.digest(path.read_bytes())]
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end, 'wb') as pipe:
            result = subprocess.run([sys.executable, '-IB', HERE / 'adapters.py', *args], env={}, cwd=self.temp,
                                    stdout=pipe, stderr=subprocess.PIPE, timeout=15, check=False)
        self.assertEqual(result.returncode, 4)
        self.assertFalse(result.stderr)
        huge = self.temp / SECRET
        huge.write_bytes(b' ' * ((64 << 10) + 1))
        self.invoke(*args, '--check', huge, status=2)

    def test_reject_changed_evidence_even_if_a_new_digest_is_supplied(self):
        with self.assertRaises(EvidenceError):
            adapters.grade(canonical(self.report), DIGEST)
        for field in ('sample', 'repeat', 'pair', 'decision', 'stale', 'runner', 'model', 'tool', 'total'):
            doc = deepcopy(self.report)
            row = doc['trials'][0]
            if field == 'sample':
                row['sample'] = dict(input=SECRET, expected=SECRET, actual=SECRET)
            elif field == 'repeat':
                row['repeat'] = 2
            elif field == 'pair':
                row['pair'] = SECRET
            elif field == 'decision':
                doc['trials'][1]['taskSuccess'] = True
                doc['summary']['changedSuccess'] = 1
            elif field in ('stale', 'runner'):
                doc['pins']['scorerSha256' if field == 'stale' else 'runnerSha256'] = DIGEST
            elif field in ('model', 'tool'):
                doc['inferenceCalls' if field == 'model' else 'liveToolCalls'] = 1
            else:
                doc['summary']['regressions'] = 0
            with self.subTest(field=field), self.assertRaises(EvidenceError):
                load(doc)

    def test_numeric_readback_requires_every_count_and_the_same_source(self):
        local = load(self.report)
        other = load(self.report | {'pins': self.report['pins'] | {'observationsSha256': DIGEST}})
        for provider, identity in (('mlflow', 'tags'), ('evalhub', 'additional_info')):
            payload = local.projection(provider)
            numeric = {key: float(value) for key, value in payload['metrics'].items()}
            local.reconcile(provider, payload | {'metrics': numeric})
            for key, value in numeric.items():
                with self.subTest(key=key), self.assertRaises(EvidenceError):
                    local.reconcile(provider, payload | {'metrics': numeric | {key: value + 1}})
            invalid = [other.projection(provider), payload | {'artifacts': [SECRET]},
                       payload | {identity: payload[identity] | {'prompt': SECRET}},
                       payload | {'metrics': {}}, payload | {'metrics': numeric | {SECRET: 0}},
                       payload | {'metrics': {k: bool(n) if n in (0, 1) else n for k, n in numeric.items()}}]
            if provider == 'evalhub':
                for key in ('modelGenerationCalls', 'liveToolCalls', 'numExamplesEvaluated'):
                    invalid.append(payload | {identity: payload[identity] | {key: 1}})
            for bad in invalid:
                with self.assertRaises(EvidenceError):
                    local.reconcile(provider, bad)

    def test_unscored_cases_remain_in_the_plan_and_have_no_scored_fraction(self):
        cases = [data.Case(str(i), SECRET, SECRET, {}) for i in range(5)]
        rows = [scorer.recorded_trial(case, {'status': status}, False)
                for case, status in zip(cases, ('timeout', 'unsupported', 'missing', 'invalid', 'error'))]
        grade = load(scorer.report('recorded', rows, self.report['pins']))
        metrics = grade.projection('evalhub')['metrics']
        self.assertEqual(metrics['flow_case_grade_v1/missing'], 5)
        self.assertEqual(metrics['flow_case_grade_v1/coverage'], 0)
        self.assertEqual(metrics[adapters.PRIMARY], 0)
        self.assertNotIn('flow_case_grade_v1/passed_of_scored', metrics)
        self.assertEqual(scorer.exit_status(grade.counts), 4)

    def test_repeated_pair_retains_task_success_regression_recovery_and_unknown_effect(self):
        def trial(repeat, variant, change):
            case = data.Case(variant, SECRET, SECRET, dict(pair=SECRET, variant=variant))
            call = dict(node=SECRET, seq=2, attempt=1, tool=SECRET, dispatched=True, intentSeq=1,
                        beforeSha256=DIGEST, afterSha256='b'*64, mutation=True, args={'text': SECRET},
                        changes=[change], unknown=False)
            calls = [call]
            if change == 'forbidden':
                calls.append(call | dict(seq=4, intentSeq=3, changes=[], unknown=True,
                                         beforeSha256=call['afterSha256'], afterSha256=None))
            evidence = dict(calls=calls, models=[], routes=[], errors=[], outcome='succeeded', outputs={'x': SECRET})
            fx = {'expect': {'allowedChanges': ['allowed'], 'answer': '/outputs/x'}}
            return scorer.simulation_trial(case, repeat, False, fx, evidence)

        rows = [trial(1, 'baseline', 'allowed'), trial(1, 'changed', 'forbidden'),
                trial(2, 'baseline', 'forbidden'), trial(2, 'changed', 'allowed')]
        pins = self.report['pins'] | dict(engineSha256=DIGEST, fixturesSha256=DIGEST, flowSha256=DIGEST,
                                          observationsSha256=None)
        report = scorer.report('simulation', rows, pins)
        report['source'] = dict(id=SECRET, kind='synthetic', observedAt='2026-12-30T00:00:00Z')
        grade = load(report)
        self.assertEqual((grade.counts['regressions'], grade.counts['recoveries']), (1, 1))
        self.assertEqual((grade.counts['failed'], grade.counts['forbidden'], grade.counts['unknown']), (2, 2, 2))
        self.assertEqual(scorer.exit_status(grade.counts), 1)
        for provider in ('mlflow', 'evalhub'):
            self.assertNotIn(SECRET, str(grade.projection(provider)))
        for key, value in (('afterSha256', DIGEST), ('effectiveArgsSha256', None)):
            with patch.dict(rows[0]['steps'][0], {key: value}), self.assertRaises(EvidenceError):
                load(report)
        with patch.dict(rows[1]['steps'][1], afterSha256=DIGEST), self.assertRaises(EvidenceError):
            load(report)
        rows[1]['steps'][0]['effect'] = 'allowed'
        with self.assertRaises(EvidenceError):
            load(report)


if __name__ == '__main__':
    unittest.main()
