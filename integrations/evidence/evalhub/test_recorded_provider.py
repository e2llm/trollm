from copy import deepcopy
import hashlib
from importlib.metadata import PackageNotFoundError, distribution
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from . import recorded_contract, recorded_provider, test_recorded


class ProviderTest(unittest.TestCase):
    def test_registration_reader_rejects_ambiguous_fields_and_nonfinite_numbers(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'provider.json'
            for raw in (b'{"runtime":{},"runtime":{"k8s":{}}}', b'{"value":NaN}'):
                path.write_bytes(raw)
                with self.assertRaises(ValueError):
                    recorded_contract.read_provider(path)

    def test_provider_pins_only_reviewed_code(self):
        code = recorded_provider.bundle_bytes()
        self.assertEqual(code, recorded_provider.bundle_bytes())
        with ZipFile(BytesIO(code)) as archive:
            self.assertEqual(archive.namelist(), [name for _, name in recorded_provider.TRUSTED_FILES])
            for source, name in recorded_provider.TRUSTED_FILES:
                self.assertEqual(archive.read(name), source.read_bytes())
        image = 'registry.invalid/inspect@sha256:' + 'a' * 64
        digest = hashlib.sha256(code).hexdigest()
        provider = recorded_provider.descriptor('trollm-recorded-test', image, digest)
        runtime = provider['runtime']['k8s']
        command = runtime['Entrypoint']
        self.assertEqual(runtime['CPURequest'], '250m')
        self.assertEqual(runtime['MemoryLimit'], '1Gi')
        self.assertIn({'Name': 'INSPECT_NO_TELEMETRY', 'Value': '1'}, runtime['Env'])
        self.assertEqual(command[:4], ['python', '-I', '-B', '-c'])
        self.assertEqual(
            provider['benchmarks'][0]['primary_score']['metric'], 'recorded_grade/confirmed_correct_of_planned'
        )
        self.assertIn(digest, command[4])
        self.assertNotIn('case-results.json', command[4])
        compile(command[4], '<recorded provider>', 'exec')

    def test_operator_pin_matches_only_exact_provider_config_and_owner(self):
        image = 'registry.invalid/inspect@sha256:' + 'a' * 64
        expected = recorded_provider.descriptor('trollm-recorded-test', image, 'b' * 64)
        fetched = deepcopy(expected)
        scope = {'provider_id': 'd5dba9c0-8487-4f47-9bba-0a8b91ad1c40', 'tenant': 'evaluation', 'owner': 'operator'}
        fetched['resource'] = {'id': scope['provider_id'], 'tenant': scope['tenant'], 'owner': scope['owner']}
        fetched['benchmarks'][0]['primary_score']['lower_is_better'] = False
        pin = recorded_contract.verify_provider_spec(expected, fetched, **scope)

        del fetched['benchmarks'][0]['dataset_size']
        del fetched['benchmarks'][0]['num_few_shot']
        self.assertEqual(recorded_contract.verify_provider_spec(expected, fetched, **scope), pin)

        with self.assertRaisesRegex(ValueError, 'identity'):
            recorded_contract.verify_provider_spec(expected, fetched, **{**scope, 'owner': 'other'})
        fetched['runtime']['k8s']['Entrypoint'] = ['python', 'other.py']
        with self.assertRaisesRegex(ValueError, 'definition'):
            recorded_contract.verify_provider_spec(expected, fetched, **scope)

    def test_loader_rejects_changed_code_before_execution(self):
        with TemporaryDirectory() as root:
            bad = Path(root) / 'tampered.zip'
            bad.write_bytes(b'tampered')
            fd = os.open(bad, os.O_RDONLY)
            with (
                patch('os.open', return_value=fd),
                patch('runpy.run_path') as execute,
                self.assertRaisesRegex(SystemExit, 'differs from the registered'),
            ):
                exec(recorded_provider.LOADER, {'BUNDLE_SHA256': 'a' * 64})
            execute.assert_not_called()

    @unittest.skipUnless(find_spec('inspect_ai'), 'optional Inspect SDK is unavailable')
    def test_real_inspect_scores_without_generation_and_reports_only_numeric_metrics(self):
        try:
            distribution('eval-hub-sdk')
        except PackageNotFoundError:
            self.skipTest('optional EvalHub SDK is unavailable')
        # Discovery can load the repository's evalhub package first. Isolate
        # the provider's interpreter just as its registered entrypoint does.
        probe = """import sys
import evalhub.adapter
sys.path.insert(0, sys.argv[1])
from integrations.evidence.evalhub.test_recorded_provider import ProviderTest
case = ProviderTest()
try:
    case.check_sdk_callbacks()
finally:
    case.doCleanups()
"""
        subprocess.run([sys.executable, '-I', '-B', '-c', probe, str(recorded_provider.ROOT)], check=True, timeout=90)

    def check_sdk_callbacks(self):
        import httpx
        from evalhub.adapter import DefaultCallbacks, JobSpec
        from inspect_ai.model import Model

        with patch.object(sys, 'path', [str(recorded_provider.HERE), *sys.path]):
            from . import recorded_adapter

        fixture = test_recorded.RecordedTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        known = test_recorded.SECRET_REFERENCE
        cases = [('prose', known, True), ('timeout', None, False), ('missing', None, None)]
        args = fixture.make_recording(cases)
        spec = JobSpec(
            id='job',
            provider_id='provider',
            benchmark_id=recorded_provider.BENCHMARK_ID,
            benchmark_index=0,
            model={'name': args[2]},
            num_examples=len(cases),
            parameters=dict(zip(('archive_sha256', 'comparison_sha256', 'candidate', 'model_sha256'), args)),
            callback_url='http://127.0.0.1:8080',
        )
        job = fixture.root / 'job.json'
        job.write_text(spec.model_dump_json())
        environment = {
            'XDG_DATA_HOME': str(fixture.root / 'data'),
            'XDG_CACHE_HOME': str(fixture.root / 'cache'),
            'INSPECT_NO_TELEMETRY': '1',
        }
        original_connect = socket.socket.connect

        def local_only(sock, *args, **kwargs):
            if sock.family != socket.AF_UNIX:
                raise AssertionError('Inspect attempted a network connection')
            return original_connect(sock, *args, **kwargs)

        events = []

        def report(request):
            self.assertEqual(str(request.url), 'http://127.0.0.1:8080/api/v1/evaluations/jobs/job/events')
            events.append(json.loads(request.content)['benchmark_status_event'])
            return httpx.Response(200)

        with (
            patch.dict(os.environ, environment),
            patch.object(sys.modules['recorded_task'], 'DATA_ROOT', fixture.root),
            patch.object(socket.socket, 'connect', local_only),
            patch.object(Model, 'generate', side_effect=AssertionError('Unexpected model generation')),
            httpx.Client(transport=httpx.MockTransport(report)) as transport,
            patch.object(DefaultCallbacks, '_create_http_client', return_value=transport),
        ):
            adapter = recorded_adapter.RecordedAdapter(job_spec_path=job)
            callbacks = DefaultCallbacks.from_adapter(adapter)
            result = adapter.run_benchmark_job(adapter.job_spec, callbacks)
            callbacks.report_results(result)
        expected = test_recorded.recorded.staged(fixture.root, *args).summary()
        expected_metrics = {
            **expected['counts'],
            'accuracy': expected['accuracy'],
            'coverage': expected['coverage'],
            'confirmed_correct_of_planned': expected['confirmedCorrectOfPlanned'],
        }
        self.assertEqual(
            events[-1]['metrics'], {f'recorded_grade/{key}': value for key, value in expected_metrics.items()}
        )
        self.assertEqual(result.overall_score, expected['confirmedCorrectOfPlanned'])
        self.assertEqual(events[-1]['status'], 'completed')
        self.assertEqual(events[-1]['additional_info']['numExamplesEvaluated'], 3)
        self.assertEqual(events[-1]['additional_info']['modelGenerationCalls'], 0)
        self.assertEqual(
            [event['phase'] for event in events[:-1]],
            ['initializing', 'loading_data', 'running_evaluation', 'post_processing'],
        )
        for raw in (known, test_recorded.SECRET_QUERY):
            self.assertNotIn(raw, json.dumps(events))
        for key, value in (
            ('model', {'name': args[2], 'url': 'https://model.invalid/v1'}),
            ('model', {'name': args[2], 'auth': {'secret_ref': 'model-secret'}}),
            ('callback_url', 'http://model.invalid:8080'),
            ('experiment_name', 'tracking'),
        ):
            bad = JobSpec.model_validate({**json.loads(spec.model_dump_json()), key: value})
            with self.assertRaises(ValueError):
                recorded_adapter.check_spec(bad)


if __name__ == '__main__':
    unittest.main()
