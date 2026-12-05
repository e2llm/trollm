from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import worker
import protocol
from recorded_contract import provider_spec_sha256
from recorded_provider import descriptor
from replay import frozen, test_frozen
from test_worker import evalhub_adapter, evalhub_error, evalhub_response

RECORDED = 'evalhub-recorded'
PROVIDER = 'd7239c43-8f88-4ef8-97da-2618bc10c225'
JOB = 'eb1f3a48-810f-424f-bc73-8f81ceefb84e'
OWNER = 'system:serviceaccount:fixture-tenant:evaluator'


class RecordedWorkerTest(unittest.TestCase):
    def setUp(self):
        fixture = test_frozen.FrozenCallTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.root
        (self.root / 'queue').mkdir()
        (self.root / 'state').mkdir()
        archive = self.root / 'stock-archive.json'
        run_spec = (
            'engineering',
            fixture.pack_file,
            fixture.prepared['packSha256'],
            fixture.write('report.json', fixture.report()),
        )
        comp = frozen.score(
            SimpleNamespace(
                run=[run_spec],
                pack=fixture.label_file,
                classifier=None,
                classifier_sha256=None,
                case_results=archive,
                output=None,
                recorded_provider=None,
            )
        )
        self.digest = comp['caseResultsSha256']
        self.raw = archive.read_bytes()
        self.evidence = protocol.document(self.raw)
        archive.rename(self.root / f'{self.digest}.json')
        self.intent = {
            'format': 'trollm.delivery-intent.v1',
            'sha256': self.digest,
            'target': RECORDED,
            'includeReviewedContent': False,
        }
        self.path = self.root / 'queue' / f'{self.digest}.{RECORDED}.json'
        self.state = self.root / 'state' / self.path.name
        worker.atomic_json(self.path, self.intent)
        self.provider = descriptor(
            'trollm-recorded-fixture', 'registry.example/inspect@sha256:' + '8' * 64, 'a' * 64
        )
        self.provider['resource'] = {'id': PROVIDER, 'tenant': 'fixture-tenant', 'owner': 'fixture'}
        self.entry = {
            'providerSpecSha256': provider_spec_sha256(self.provider),
            'jobOwner': OWNER,
            'archiveSha256': self.digest,
            'comparisonSha256': 'c' * 64,
            'casePackSha256': self.evidence['casePackSha256'],
            'candidate': 'engineering',
            'modelSha256': fixture.pack['modelSha256'],
            'providerId': PROVIDER,
            'datasetPvc': 'engineering-data',
            'caseCount': len(self.evidence['pack']['cases']),
        }
        self.allowlist = self.root / 'recorded-handoffs.json'
        self.write_handoffs([self.entry])
        self.adapter = worker.RecordedEvalHub(
            'https://eval.example', 'fixture-token', 'fixture-tenant', worker.load_recorded_handoffs(self.allowlist)
        )

    def write_handoffs(self, rows, format=worker.EVALHUB_RECORDED_FORMAT):
        worker.atomic_json(self.allowlist, {'format': format, 'entries': rows})

    def job(self):
        payload = self.adapter.prepare(self.digest, self.intent, self.evidence)
        return payload['request'] | {
            'resource': {'id': JOB, 'tenant': 'fixture-tenant', 'owner': OWNER},
            'status': {'state': 'pending'},
            'results': {},
        }

    def test_delivers_only_operator_pinned_offline_configuration(self):
        job = self.job()
        self.assertEqual(job['model'], {'name': 'engineering'})
        [bench] = job['benchmarks']
        self.assertEqual(
            bench,
            {
                'id': 'trollm-recorded-grade',
                'provider_id': PROVIDER,
                'test_data_ref': {'type': 'pre_recorded_data', 'pvc': {'claim_name': 'engineering-data'}},
                'parameters': {
                    'archive_sha256': self.digest,
                    'comparison_sha256': 'c' * 64,
                    'num_examples': 2,
                    'candidate': 'engineering',
                    'model_sha256': self.entry['modelSha256'],
                },
                'primary_score': {'metric': 'recorded_grade/confirmed_correct_of_planned'},
            },
        )
        self.assertNotEqual(job['name'], 'trollm-' + self.digest)
        defaults = deepcopy(job)
        defaults['model'].update(url='', auth=None, parameters={}, card_url='')
        defaults['benchmarks'][0]['primary_score']['lower_is_better'] = False
        defaults['benchmarks'][0]['hardware_config'] = None
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': []}),
                evalhub_response(200, self.provider),
                evalhub_response(202, job),
                evalhub_response(200, defaults),
                evalhub_response(200, self.provider),
            ],
        ) as transport:
            self.assertEqual(worker.process(self.root, self.path, self.adapter), 'completed')
        requests = [call.args[0] for call in transport.call_args_list]
        self.assertEqual([request.get_method() for request in requests], ['GET', 'GET', 'POST', 'GET', 'GET'])
        self.assertTrue(requests[1].full_url.endswith('/providers/' + PROVIDER))
        self.assertIsNone(requests[1].data)
        sent = json.loads(requests[2].data)
        self.assertEqual(sent, {key: job[key] for key in ('name', 'tags', 'model', 'benchmarks')})
        self.assertTrue(all(request.headers['X-tenant'] == 'fixture-tenant' for request in requests))
        self.assertEqual(json.loads(self.state.read_bytes())['remoteId'], JOB)

    def test_ambiguous_create_fences_and_keeps_live_mode_independent(self):
        live_path = self.root / 'queue' / f'{self.digest}.evalhub.json'
        live_state = self.root / 'state' / live_path.name
        live_intent = self.intent | {'target': 'evalhub'}
        worker.atomic_json(live_path, live_intent)
        worker.atomic_json(
            live_state,
            {
                'format': 'trollm.delivery-state.v1',
                'state': 'fenced',
                'intentSha256': worker.sha(protocol.canonical(live_intent)),
                'requestSha256': 'f' * 64,
                'remoteId': None,
            },
        )
        original_liveness = live_state.read_bytes()
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': []}),
                evalhub_response(200, self.provider),
                evalhub_error(503),
            ],
        ) as transport, self.assertRaises(worker.EvalHubHttpError):
            worker.process(self.root, self.path, self.adapter)
        self.assertEqual(transport.call_count, 3)
        self.assertEqual(json.loads(self.state.read_bytes())['state'], 'fenced')
        self.assertEqual(
            worker.evalhub_http_evidence(self.root, self.digest, RECORDED)['historicalHttpFailures'],
            {'create': 503},
        )
        self.assertEqual(worker.evalhub_http_evidence(self.root, self.digest), {})
        with patch.object(
            sys, 'argv', ['worker.py', '--root', str(self.root), '--evalhub-recorded-http-evidence', self.digest]
        ), redirect_stdout(io.StringIO()) as receipt:
            self.assertEqual(worker.main(), 0)
        self.assertEqual(json.loads(receipt.getvalue())['historicalHttpFailures'], {'create': 503})

        old_job = self.job() | {'name': 'trollm-' + self.digest}
        with patch.object(
            self.adapter.opener, 'open', return_value=evalhub_response(200, {'items': [old_job]})
        ) as calls:
            self.assertEqual(worker.process(self.root, self.path, self.adapter), 'fenced')
            self.assertEqual(calls.call_count, 1)
            self.assertEqual(calls.call_args.args[0].get_method(), 'GET')
        job = self.job()
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': [job]}),
                evalhub_response(200, job),
                evalhub_response(200, self.provider),
                evalhub_response(200, job),
                evalhub_response(200, self.provider),
            ],
        ) as transport:
            self.assertEqual(worker.process(self.root, self.path, self.adapter), 'completed')
        self.assertTrue(all(call.args[0].get_method() == 'GET' for call in transport.call_args_list))
        self.assertEqual(live_state.read_bytes(), original_liveness)

    def test_fence_remains_bound_to_original_operator_request(self):
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': []}),
                evalhub_response(200, self.provider),
                evalhub_error(502),
            ],
        ), self.assertRaises(worker.EvalHubHttpError):
            worker.process(self.root, self.path, self.adapter)
        original_state = self.state.read_bytes()
        for mutation in ({'providerSpecSha256': 'b' * 64}, {'jobOwner': 'other'}):
            self.adapter.handoffs[self.digest] = self.entry | mutation
            with patch.object(self.adapter.opener, 'open') as transport, self.assertRaisesRegex(
                protocol.EvidenceError, 'request changed'
            ):
                worker.process(self.root, self.path, self.adapter)
            transport.assert_not_called()
            self.assertEqual(self.state.read_bytes(), original_state)

    def test_lost_create_cannot_adopt_job_when_provider_changes_or_readback_fails(self):
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': []}),
                evalhub_response(200, self.provider),
                evalhub_error(503),
            ],
        ), self.assertRaises(worker.EvalHubHttpError):
            worker.process(self.root, self.path, self.adapter)
        frozen_state = self.state.read_bytes()
        job = self.job()
        drifted = deepcopy(self.provider)
        drifted['runtime']['k8s']['Entrypoint'] = ['python', 'replacement.py']
        for answer, failure in (
            (evalhub_response(200, drifted), protocol.EvidenceError),
            (evalhub_error(403), worker.EvalHubHttpError),
        ):
            with patch.object(
                self.adapter.opener,
                'open',
                side_effect=[
                    evalhub_response(200, {'items': [job]}),
                    evalhub_response(200, job),
                    answer,
                ],
            ) as transport, self.assertRaises(failure):
                worker.process(self.root, self.path, self.adapter)
            self.assertEqual(self.state.read_bytes(), frozen_state)
            self.assertTrue(all(call.args[0].get_method() == 'GET' for call in transport.call_args_list))
        receipt = worker.evalhub_http_evidence(self.root, self.digest, RECORDED)
        self.assertEqual(receipt['historicalHttpFailures'], {'create': 503, 'provider': 403})

    def test_same_tenant_job_with_different_owner_is_not_adopted(self):
        job = self.job()
        job['resource']['owner'] = 'other'
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': [job]}),
                evalhub_response(200, job),
            ],
        ) as transport:
            self.assertEqual(worker.process(self.root, self.path, self.adapter), 'error')
        self.assertEqual(transport.call_count, 2)
        self.assertTrue(all(call.args[0].get_method() == 'GET' for call in transport.call_args_list))
        self.assertIsNone(json.loads(self.state.read_bytes())['remoteId'])

        self.adapter.handoffs[self.digest] = {key: value for key, value in self.entry.items() if key != 'jobOwner'}
        payload = self.adapter.prepare(self.digest, self.intent, self.evidence)
        self.assertNotIn('jobOwner', payload)
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, job),
                evalhub_response(200, self.provider),
            ],
        ):
            self.adapter.complete(self.digest, payload, JOB, None, None)

    def test_provider_uuid_cannot_hide_mutated_runtime_or_tenant(self):
        for changed in (
            lambda provider: provider['runtime']['k8s'].update(Entrypoint=['python', 'other.py']),
            lambda provider: provider['benchmarks'][0]['primary_score'].update(lower_is_better=True),
            lambda provider: provider['resource'].update(tenant='foreign-tenant'),
            lambda provider: provider['resource'].update(id=JOB),
        ):
            provider = deepcopy(self.provider)
            changed(provider)
            with patch.object(
                self.adapter.opener,
                'open',
                side_effect=[
                    evalhub_response(200, {'items': []}),
                    evalhub_response(200, provider),
                ],
            ) as transport:
                self.assertEqual(worker.process(self.root, self.path, self.adapter), 'error')
            self.assertTrue(all(call.args[0].get_method() == 'GET' for call in transport.call_args_list))
            state = json.loads(self.state.read_bytes())
            self.assertIsNone(state['requestSha256'])
            self.assertIsNone(state['remoteId'])

    def test_provider_http_preflight_is_reported_without_fencing_create(self):
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': []}),
                evalhub_error(403),
            ],
        ):
            self.assertEqual(worker.process(self.root, self.path, self.adapter), 'error')
        receipt = worker.evalhub_http_evidence(self.root, self.digest, RECORDED)
        self.assertEqual(receipt['historicalHttpFailures'], {'provider': 403})

    def test_create_acknowledgement_with_foreign_configuration_never_binds_id(self):
        wrong = self.job()
        wrong['resource']['tenant'] = 'foreign-tenant'
        with patch.object(
            self.adapter.opener,
            'open',
            side_effect=[
                evalhub_response(200, {'items': []}),
                evalhub_response(200, self.provider),
                evalhub_response(202, wrong),
            ],
        ), self.assertRaises(protocol.EvidenceError):
            worker.process(self.root, self.path, self.adapter)
        state = json.loads(self.state.read_bytes())
        self.assertEqual(state['state'], 'fenced')
        self.assertIsNone(state['remoteId'])

    def test_readback_rejects_model_transport_exports_wrong_benchmark_id_or_changed_pins(self):
        expected = self.adapter.prepare(self.digest, self.intent, self.evidence)
        for changed in (
            lambda job: job['model'].update(url='https://actual-model.example'),
            lambda job: job['model'].update(auth={'secret_ref': 'secret'}),
            lambda job: job.update(exports={'oci': {}}),
            lambda job: job.update(experiment={'name': 'extra'}),
            lambda job: job['benchmarks'][0].update(provider_id='inspect'),
            lambda job: job['benchmarks'][0]['parameters'].update(comparison_sha256='b' * 64),
            lambda job: job['benchmarks'][0]['parameters'].update(num_examples=2.0),
            lambda job: job['resource'].update(id=PROVIDER),
            lambda job: job['resource'].update(owner='another-service-account'),
            lambda job: job['benchmarks'][0]['test_data_ref'].update(type='data_set'),
        ):
            invalid = self.job()
            changed(invalid)
            with patch.object(self.adapter, 'request', return_value=invalid), self.assertRaises(
                protocol.EvidenceError
            ):
                self.adapter.complete(self.digest, expected, JOB, None, None)

    def test_duplicate_allowlist_or_source_pin_mismatch_is_rejected(self):
        self.write_handoffs([self.entry, self.entry | {'candidate': 'other'}])
        with self.assertRaises(protocol.EvidenceError):
            worker.load_recorded_handoffs(self.allowlist)
        self.write_handoffs([{key: value for key, value in self.entry.items() if key != 'providerSpecSha256'}])
        with self.assertRaises(protocol.EvidenceError):
            worker.load_recorded_handoffs(self.allowlist)
        self.write_handoffs([self.entry | {'modelUrl': 'https://model.example'}])
        with self.assertRaises(protocol.EvidenceError):
            worker.load_recorded_handoffs(self.allowlist)
        self.write_handoffs([self.entry], 'trollm.evalhub-handoffs.v1')
        with self.assertRaises(protocol.EvidenceError):
            worker.load_recorded_handoffs(self.allowlist)
        for patch_entry in (
            {'candidate': 'missing'},
            {'modelSha256': '0' * 64},
            {'caseCount': 1},
            {'casePackSha256': '0' * 64},
        ):
            self.adapter.handoffs[self.digest] = self.entry | patch_entry
            with self.assertRaises(protocol.EvidenceError):
                self.adapter.prepare(self.digest, self.intent, self.evidence)

    def test_environment_requires_explicit_recorded_target_and_never_falls_back_to_live(self):
        live = evalhub_adapter()
        with self.assertRaises(protocol.EvidenceError):
            live.prepare(self.digest, self.intent, self.evidence)
        environment = {
            'TROLLM_EVALHUB_RECORDED_HANDOFFS': str(self.allowlist),
            'TROLLM_EVALHUB_URL': 'https://eval.example',
            'TROLLM_EVALHUB_TOKEN': 'fixture-token',
            'TROLLM_EVALHUB_TENANT': 'fixture-tenant',
        }
        with patch.dict(os.environ, environment, clear=True), patch.object(
            worker, 'evalhub_from_environment', return_value=live
        ) as live_factory:
            self.assertEqual(worker.adapters_from_environment(), {'evalhub': live})
            with patch.dict(os.environ, {'TROLLM_DELIVERY_TARGETS': RECORDED}):
                adapters = worker.adapters_from_environment()
                self.assertIsInstance(adapters[RECORDED], worker.RecordedEvalHub)
                self.assertEqual(list(adapters), [RECORDED])
            live_factory.assert_called_once()
        with patch.dict(
            os.environ,
            {'TROLLM_DELIVERY_TARGETS': RECORDED, 'TROLLM_EVALHUB_HANDOFFS': str(self.allowlist)},
            clear=True,
        ):
            self.assertIsInstance(worker.adapters_from_environment()[RECORDED], worker.UnavailableTarget)

    def test_lookup_refuses_incomplete_pagination_or_duplicate_matches(self):
        expected = self.adapter.prepare(self.digest, self.intent, self.evidence)
        job = self.job()
        for payload in ({'items': [], 'page': {'next': {'href': 'placeholder'}}}, {'items': [job, job]}):
            with patch.object(self.adapter, 'request', return_value=payload), self.assertRaises(
                protocol.EvidenceError
            ):
                self.adapter.find(self.digest, expected)

    def test_unallowlisted_archive_stops_before_network_calls(self):
        del self.adapter.handoffs[self.digest]
        with patch.object(self.adapter.opener, 'open') as transport, redirect_stderr(io.StringIO()):
            self.assertTrue(worker.run(self.root, {RECORDED: self.adapter}))
            transport.assert_not_called()
        self.assertEqual(json.loads(self.state.read_bytes())['state'], 'blocked')
