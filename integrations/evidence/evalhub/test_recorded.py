from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from . import recorded
from replay import frozen
from replay import test_frozen

SECRET_QUERY = 'synthetic query that must stay private'
SECRET_RESPONSE = 'synthetic response that must stay private'
SECRET_REFERENCE = 'synthetic reference that must stay private'
MODEL = '8' * 64


class RecordedTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make_recording(self, cases, *, classifier=None, reference=SECRET_REFERENCE):
        labels_pin = 'f' * 64 if classifier is not None else None
        pack_id = 'frozen-coder-' + labels_pin if labels_pin else 'synthetic'
        pack = {
            'format': recorded.protocol.PACK,
            'id': pack_id,
            'cases': [
                {
                    'id': f'case-{i}',
                    'scenario': 'example',
                    'rubric': 'exact-text',
                    'query': SECRET_QUERY,
                    'reference': reference,
                }
                for i in range(len(cases))
            ],
        }
        pack_digest = frozen.fingerprint(pack)
        session = {
            'candidate': 'engineering',
            'modelSha256': MODEL,
            'runId': str(uuid4()),
            'sourceSha256': 'a' * 64,
            'reportSha256': 'b' * 64,
            'packSha256': 'c' * 64,
            'buildSha256': 'd' * 64,
            'executionPlatform': 'linux',
            'planned': len(cases),
            'cases': [],
        }
        observations = []
        failed = confirmed = known = correct = 0
        for case, (status, response, exact) in zip(pack['cases'], cases):
            detail = {'caseId': case['id'], 'status': status, 'exact': exact}
            session['cases'].append(detail)
            known += exact is not None
            correct += exact is True
            failed += status in recorded.FAILURES
            if status in recorded.FINISHES:
                detail['finish'] = recorded.FINISHES[status]
            if status not in recorded.REPLIES | recorded.FAILURES | recorded.WITHHELD:
                continue
            confirmed += 1
            raw = 'original model reply' if classifier else response or case['reference']
            detail['replySha256'] = hashlib.sha256(raw.encode()).hexdigest()
            trial_id = recorded.expected_trial(session, detail, classifier)
            trial = {
                'id': trial_id,
                'caseId': case['id'],
                'casePackSha256': pack_digest,
                'candidate': session['candidate'],
                'modelSha256': MODEL,
            }
            base = {
                'format': recorded.protocol.FORMAT,
                'trial': trial,
                'source': {'kind': 'host', 'name': 'Synthetic recording', 'sha256': session['reportSha256']},
            }
            fitness = {
                'device': 'test',
                'model': MODEL,
                'runtime': 'test',
                'precision': 'test',
                'contextTokens': 1024,
                'requestedCompute': 'test',
                'metrics': {'inputTokens': 1},
                'toolVersions': {'replayBuildSha256': session['buildSha256']},
            }
            observations.append(dict(base, id=trial_id + '-fitness', axis='deviceFitness', data=fitness))
            if status in recorded.REPLIES | recorded.FAILURES:
                outcome = (
                    'response' if status in recorded.REPLIES else 'timeout' if status == 'timeout' else 'error'
                )
                data = {'outcome': outcome}
                if outcome == 'response':
                    data['response'] = response
                observations.append(dict(base, id=trial_id + '-semantic', axis='semanticQuality', data=data))
        session.update(
            confirmedModelCalls=confirmed,
            knownCorrect=correct,
            knownIncorrect=known - correct - failed,
            failedCalls=failed,
            unscored=len(cases) - known,
        )
        archive = {
            'format': recorded.case_results.FORMAT,
            'pack': pack,
            'casePackSha256': pack_digest,
            'observations': observations,
        }
        archive_pin = self.write(recorded.ARCHIVE_NAME, archive)
        comparison = {
            'format': recorded.COMPARISON_FORMAT,
            'casePackSha256': labels_pin or pack_digest,
            'classifierSha256': classifier,
            'sessions': [session],
            'caseResultsSha256': archive_pin,
        }
        comparison_pin = self.write(recorded.COMPARISON_NAME, comparison)
        return archive_pin, comparison_pin, session['candidate'], MODEL

    def write(self, name, obj):
        raw = recorded.protocol.canonical(obj) + b'\n'
        (self.root / name).write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    def test_scores_recorded_text_and_keeps_each_coverage_category(self):
        args = self.make_recording(
            [
                ('prose', SECRET_REFERENCE, True),
                ('prose', SECRET_RESPONSE, False),
                ('timeout', None, False),
                ('submission-unconfirmed', None, None),
                ('missing', None, None),
                ('unsupported', None, None),
                ('exact-text-fingerprint', None, True),
            ]
        )
        result = recorded.staged(self.root, *args).summary()
        counts = result['counts']
        self.assertEqual((counts['correct'], counts['incorrect'], counts['scoreable']), (1, 1, 3))
        self.assertEqual((counts['planned'], counts['confirmed_model_calls'], counts['known']), (7, 4, 4))
        self.assertEqual(counts['host_known_correct'], 2)
        for key in (
            'timeout',
            'failed_calls',
            'submission_unconfirmed',
            'missing',
            'unsupported',
            'exact_text_fingerprint',
        ):
            self.assertEqual(counts[key], 1)
        self.assertEqual(result['coverage'], 3 / 7)
        self.assertEqual(result['accuracy'], 1 / 3)
        self.assertEqual(result['confirmedCorrectOfPlanned'], 1 / 7)
        self.assertEqual(result['gradingInput'], 'recorded-response-text')
        for raw in (SECRET_QUERY, SECRET_RESPONSE, SECRET_REFERENCE):
            self.assertNotIn(raw, json.dumps(result))

    def test_grades_the_normalized_decision_and_preserves_invalid_reply(self):
        reference = '{"kind":"route","route":"continue"}'
        args = self.make_recording(
            [
                ('route', reference, True),
                ('route', '{"kind":"route","route":"stop"}', False),
                ('invalid-reply', None, False),
                ('reply-withheld', None, None),
            ],
            classifier='2' * 64,
            reference=reference,
        )
        result = recorded.staged(self.root, *args).summary()
        self.assertEqual(result['gradingInput'], 'host-normalized-decision')
        self.assertEqual(result['classifierSha256'], '2' * 64)
        counts = result['counts']
        self.assertEqual((counts['route'], counts['invalid_reply'], counts['reply_withheld']), (2, 1, 1))
        self.assertEqual((counts['correct'], counts['incorrect'], counts['scoreable']), (1, 1, 3))

    def test_zero_independently_scoreable(self):
        args = self.make_recording([('exact-text-fingerprint', None, True), ('missing', None, None)])
        result = recorded.staged(self.root, *args).summary()
        self.assertIsNone(result['accuracy'])
        self.assertEqual(result['confirmedCorrectOfPlanned'], 0)
        self.assertEqual((result['coverage'], result['counts']['correct'], result['counts']['known']), (0, 0, 1))

    def test_checks_byte_pins_model_and_companion_grade(self):
        args = self.make_recording([('prose', SECRET_RESPONSE, False)])
        archive = self.root / recorded.ARCHIVE_NAME
        raw = archive.read_bytes()
        archive.write_bytes(raw + b' ')
        with self.assertRaises(recorded.protocol.EvidenceError):
            recorded.staged(self.root, *args)
        archive.write_bytes(raw)
        with self.assertRaises(recorded.protocol.EvidenceError):
            recorded.staged(self.root, *args[:-1], '9' * 64)
        comparison = self.root / recorded.COMPARISON_NAME
        comp = json.loads(comparison.read_bytes())
        comp['sessions'][0]['cases'][0]['exact'] = True
        pin = self.write(recorded.COMPARISON_NAME, comp)
        with self.assertRaises(recorded.protocol.EvidenceError):
            recorded.staged(self.root, args[0], pin, *args[2:])

    def test_reads_original_frozen_score_output(self):
        fixture = test_frozen.FrozenCallTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        report_path = fixture.write('report.json', fixture.report())
        run = ('engineering', fixture.pack_file, fixture.prepared['packSha256'], report_path)
        arguments = SimpleNamespace(
            pack=fixture.label_file,
            run=[run],
            classifier=None,
            classifier_sha256=None,
            case_results=self.root / recorded.ARCHIVE_NAME,
            output=None,
            recorded_provider=None,
        )
        comp = frozen.score(arguments)
        comparison_pin = self.write(recorded.COMPARISON_NAME, comp)
        result = recorded.staged(
            self.root, comp['caseResultsSha256'], comparison_pin, 'engineering', fixture.pack['modelSha256']
        ).summary()
        self.assertEqual(result['counts']['scoreable'], 2)
        self.assertEqual(result['counts']['planned'], 2)

    def terminal_job(self, source):
        from . import recorded_job

        planned = len(source.cases)
        remote = {
            'remote_id': str(uuid4()),
            'provider_id': str(uuid4()),
            'tenant': 'staged-tenant',
            'dataset_pvc': 'reviewed-data',
        }
        provenance = source.provenance
        job = recorded_job.job_request(
            provenance['archiveSha256'],
            provenance['comparisonSha256'],
            provenance['candidate'],
            provenance['modelSha256'],
            remote['provider_id'],
            remote['dataset_pvc'],
            planned,
        )
        job.pop('tags')  # Terminal retrieval can also follow an operator-submitted job.
        bench = {'id': recorded_job.BENCHMARK_ID, 'provider_id': remote['provider_id'], 'benchmark_index': 0}
        summary = source.summary()
        counts = {
            **summary['counts'],
            'confirmed_correct_of_planned': summary['confirmedCorrectOfPlanned'],
            'coverage': summary['coverage'],
        }
        if summary['accuracy'] is not None:
            counts['accuracy'] = summary['accuracy']
        metrics = {f'recorded_grade/{key}': value for key, value in counts.items()}
        job.update(
            resource={'id': remote['remote_id'], 'tenant': remote['tenant'], 'owner': 'fixture-service-account'},
            status={'state': 'completed', 'benchmarks': [bench | {'status': 'completed'}]},
            results={
                'benchmarks': [
                    bench
                    | {
                        'metrics': metrics,
                        'metrics_schema': [{'name': key, 'type': 'numeric'} for key in metrics],
                        'additional_info': provenance
                        | {
                            'framework': 'inspect-ai',
                            'frameworkVersion': '0.3.276',
                            'modelGenerationCalls': 0,
                            'numExamplesEvaluated': planned,
                        },
                        'artifacts': {
                            'evalhub.env_card': {'framework_name': 'inspect-ai', 'framework_version': '0.3.276'}
                        },
                    }
                ]
            },
        )
        return job, remote

    def test_terminal_job_cli_reconciles_full_metric_and_provenance_map(self):
        args = self.make_recording([('prose', SECRET_REFERENCE, True), ('missing', None, None)])
        source = recorded.staged(self.root, *args)
        job, remote = self.terminal_job(source)
        self.write('job.json', job)
        opts = [
            str(self.root),
            '--archive-sha256',
            args[0],
            '--comparison-sha256',
            args[1],
            '--candidate',
            args[2],
            '--model-sha256',
            args[3],
            '--job-result',
            str(self.root / 'job.json'),
            '--job-id',
            remote['remote_id'],
            '--provider-id',
            remote['provider_id'],
            '--tenant',
            remote['tenant'],
            '--dataset-pvc',
            remote['dataset_pvc'],
            '--job-owner',
            'fixture-service-account',
        ]
        with patch.object(sys, 'argv', ['recorded.py', *opts]), redirect_stdout(io.StringIO()) as output:
            recorded.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result['evalHub']['jobId'], remote['remote_id'])
        self.assertEqual(result['evalHub']['jobOwner'], 'fixture-service-account')
        self.assertEqual(
            (result['accuracy'], result['coverage'], result['confirmedCorrectOfPlanned']), (1.0, 0.5, 0.5)
        )
        for raw in (SECRET_QUERY, SECRET_RESPONSE, SECRET_REFERENCE):
            self.assertNotIn(raw, output.getvalue())

    def test_terminal_job_rejects_unexpected_metrics_source_or_content(self):
        from . import recorded_job

        args = self.make_recording([('reply-withheld', None, None)], classifier='2' * 64)
        source = recorded.staged(self.root, *args)
        job, remote = self.terminal_job(source)
        result = recorded_job.verify_terminal_result(job, source, **remote)
        self.assertIsNone(result['accuracy'])
        self.assertEqual(result['confirmedCorrectOfPlanned'], 0)
        with self.assertRaisesRegex(recorded.protocol.EvidenceError, 'job owner differs'):
            recorded_job.verify_terminal_result(job, source, owner='wrong-owner', **remote)
        for scope, key, value in (
            ('job', 'exports', {'oci': {}}),
            ('status', 'state', 'running'),
            ('resource', 'id', str(uuid4())),
            ('resource', 'tenant', 'other'),
            ('bench', 'provider_id', str(uuid4())),
            ('metrics', 'recorded_grade/accuracy', 0.0),
            ('metrics', 'recorded_grade/confirmed_correct_of_planned', False),
            ('info', 'modelGenerationCalls', 1),
            ('info', 'labelPackSha256', '0' * 64),
            ('info', 'archiveSha256', '0' * 64),
            ('info', 'modelSha256', '0' * 64),
            ('info', 'text', SECRET_RESPONSE),
            ('artifacts', 'oci_reference', 'test'),
            ('card', 'custom', {'reply': SECRET_RESPONSE}),
        ):
            edited = deepcopy(job)
            bench = edited['results']['benchmarks'][0]
            sections = {
                'job': edited,
                'status': edited['status'],
                'resource': edited['resource'],
                'bench': bench,
                'metrics': bench['metrics'],
                'info': bench['additional_info'],
                'artifacts': bench['artifacts'],
                'card': bench['artifacts']['evalhub.env_card'],
            }
            sections[scope][key] = value
            with self.subTest(scope=scope, key=key), self.assertRaises(recorded.protocol.EvidenceError):
                recorded_job.verify_terminal_result(edited, source, **remote)

    def test_capsule_imports_do_not_search_the_parent_directory(self):
        from . import recorded_provider

        parent = self.root
        capsule = parent / 'trollm-recorded-fixture'
        with ZipFile(io.BytesIO(recorded_provider.bundle_bytes())) as packed:
            packed.extractall(capsule)
        shadow = parent / 'delivery'
        shadow.mkdir()
        (shadow / '__init__.py').write_text('raise AssertionError("import from capsule parent")')
        script = (
            'import pathlib, sys; '
            'root = pathlib.Path(sys.argv[1]); '
            'sys.path.insert(0, str(root)); '
            'import recorded, case_results, protocol; '
            'assert pathlib.Path(case_results.__file__).is_relative_to(root); '
            'assert pathlib.Path(protocol.__file__).is_relative_to(root); '
            'assert str(root.parent) not in sys.path'
        )
        subprocess.run(
            [sys.executable, '-I', '-B', '-c', script, str(capsule)],
            cwd=parent,
            env=os.environ | {'PYTHONPATH': str(parent)},
            check=True,
            capture_output=True,
            timeout=15,
        )

    @unittest.skipUnless(importlib.util.find_spec('inspect_ai'), 'optional Inspect AI SDK is unavailable')
    def test_inspect_evaluates_without_generation_or_raw_logs(self):
        import inspect_ai
        from inspect_ai.model import Model
        from . import recorded_task

        original_connect = socket.socket.connect

        def local_connect(sock, *args, **kwargs):
            if sock.family != socket.AF_UNIX:
                raise AssertionError('Inspect attempted a network connection')
            return original_connect(sock, *args, **kwargs)

        exact_text = ('prose', SECRET_REFERENCE, True)
        other_text = ('prose', SECRET_RESPONSE, False)
        trials = (
            ([exact_text, exact_text, other_text], None, 2 / 3, 1.0, 2 / 3),
            ([other_text, other_text, other_text], None, 0, 1.0, 0),
            ([('reply-withheld', None, None)], '2' * 64, 0, 0, None),
        )
        for index, (cases, classifier, confirmed_fraction, coverage, accuracy) in enumerate(trials):
            args = self.make_recording(cases, classifier=classifier)
            expected = recorded.staged(self.root, *args).summary()
            log_dir = self.root / f'logs-{index}'
            env = {
                'XDG_DATA_HOME': str(self.root / 'xdg-data'),
                'XDG_CACHE_HOME': str(self.root / 'xdg-cache'),
                'INSPECT_NO_TELEMETRY': '1',
            }
            console = io.StringIO()
            with (
                patch.dict(os.environ, env),
                patch.object(recorded_task, 'DATA_ROOT', self.root),
                redirect_stdout(console),
                redirect_stderr(console),
                patch.object(socket.socket, 'connect', local_connect),
                patch.object(Model, 'generate', side_effect=AssertionError('Unexpected model generation')),
            ):
                logs = inspect_ai.eval(
                    recorded_task.recorded(*args),
                    model=None,
                    display='none',
                    log_dir=str(log_dir),
                    log_format='json',
                )
            self.assertEqual(logs[0].status, 'success')
            self.assertEqual(len(logs[0].samples), len(cases))
            paths = [*log_dir.glob('*.json'), *self.root.glob('xdg-data/inspect_ai/traces/*')]
            self.assertTrue(paths)
            for content in [console.getvalue(), *(path.read_text() for path in paths)]:
                for raw in (SECRET_QUERY, SECRET_RESPONSE, SECRET_REFERENCE):
                    self.assertNotIn(raw, content)
            metrics = {key: value.value for score in logs[0].results.scores for key, value in score.metrics.items()}
            self.assertEqual(metrics['confirmed_correct_of_planned'], confirmed_fraction)
            self.assertEqual(expected['confirmedCorrectOfPlanned'], confirmed_fraction)
            self.assertEqual(metrics['coverage'], coverage)
            self.assertEqual(metrics.get('accuracy'), accuracy)
            for key, count in expected['counts'].items():
                self.assertEqual(metrics[key], count)
