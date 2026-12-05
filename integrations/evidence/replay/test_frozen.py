import copy
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from . import frozen, worker_sources
from .test_android_segments import bundle, worker_archive


class FrozenCallTest(unittest.TestCase):
    def test_explicit_export_commands_print_only_transfer_receipts(self):
        args = [sys.executable, '-I', '-B', frozen.__file__, 'score', '--pack', str(self.label_file),
                '--run', 'candidate', str(self.pack_file), self.prepared['packSha256'],
                str(self.write('returned.json', self.report()))]
        for flag, key in (('--session-metrics', 'sessionMetrics'), ('--recorded-provider', 'recordedProvider')):
            with self.subTest(flag=flag):
                out = subprocess.check_output([*args, flag, str(self.root/key)])
                self.assertEqual(set(json.loads(out)), {key})
                self.assertNotIn(b'x86_64', out)
                self.assertNotIn(b'runId', out)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.labels = {
            'format': frozen.protocol.PACK,
            'id': 'decide',
            'cases': [
                {
                    'id': 'one',
                    'scenario': 'first',
                    'query': 'é\nChoose one.',
                    'reference': 'reviewed one',
                    'rubric': 'exact-text',
                },
                {
                    'id': 'two',
                    'scenario': 'second',
                    'query': 'Choose two.',
                    'reference': 'reviewed two',
                    'rubric': 'exact-text',
                },
            ],
        }
        self.label_file = self.write('labels.json', self.labels)
        label_pin = frozen.protocol.load_pack(self.label_file)[1]
        self.flow = self.root / 'flow.tar'
        installation, entry, flow_pin = bundle(self.flow)
        workers = []
        for case in self.labels['cases']:
            manifest = worker_archive(
                self.root / case['id'],
                installation,
                entry,
                case['query'],
                duration={'secs': 2, 'nanos': 321},
                stops=['X', 'Y'],
                max_tokens=8,
            )
            workers.append(
                {
                    'manifest': str(manifest.relative_to(self.root)),
                    'manifestSha256': frozen.compare.sha(manifest.read_bytes()),
                    'sourceCasePackSha256': None,
                    'cases': [{'caseId': case['id'], 'eventSeq': 121}],
                }
            )
        index = self.write(
            'index.json', {'format': worker_sources.FORMAT, 'casePackSha256': label_pin, 'workers': workers}
        )
        weights = self.root / 'model.gguf'
        weights.write_bytes(b'GGUF-unit-test')
        model_pin = frozen.compare.sha(weights.read_bytes())
        descriptor = self.write(
            'model.json',
            {
                'url': 'urn:sha256:' + model_pin,
                'sha256': model_pin,
                'sizeBytes': weights.stat().st_size,
                'label': 'Test model',
                'ctx': 512,
                'temperature': 0.2,
                'topP': 0.95,
            },
        )
        self.pack_file = self.root / 'frozen.json'
        self.args = SimpleNamespace(
            pack=self.label_file,
            model=descriptor,
            weights=weights,
            seed=42,
            flow=self.flow,
            flow_sha256=flow_pin,
            worker_sources=index,
            requests=None,
            journal=None,
            capture=None,
            segments=None,
            segments_sha256=None,
            classifier=None,
            classifier_sha256=None,
            output=self.pack_file,
            check=None,
        )
        self.prepared = frozen.prepare(self.args)
        self.pack = json.loads(self.pack_file.read_bytes())

    def write(self, name, value):
        path = self.root / name
        path.write_bytes(frozen.protocol.canonical(value) + b'\n')
        return path

    def report(self, *, actual_text=True):
        report = {k: self.pack[k] for k in ('casePackSha256', 'sourceSha256', 'modelSha256', 'engine', 'settings')}
        report.update(
            format=frozen.RESULT,
            runId=str(uuid4()),
            packSha256=self.prepared['packSha256'],
            device={'architecture': 'x86_64', 'buildSha256': '8' * 64, 'revision': 'a' * 40},
            executionPlatform='linux',
            planned=2,
            completed=2,
            state='succeeded',
            contentCaptured=actual_text,
            includeContent=actual_text,
            modelBytes=14,
            runtime='llama.cpp',
            toolDispatches=0,
            contentOmissions=0,
            deviceSamples=[],
            elapsedMs=50,
            hardwareProfile=None,
            omittedDeviceSamples=0,
            cancelRequested=False,
            failure=None,
            preparation={'loadMs': 4, 'weightVerifyMs': 2, 'tracePreparationId': None},
            pendingCase=None,
            cases=[],
        )
        for i, item in enumerate(self.pack['cases']):
            text = self.labels['cases'][i]['reference']
            row = {k: item[k] for k in ('id', 'sourceEventSeq', 'sourceLinkSha256', 'requestSha256')}
            row.update(
                grammarSha256=None,
                modelState='reused-model' if i else 'fresh-model',
                finish='stop',
                rawReplySha256=frozen.compare.sha(text.encode()),
                replyBytes=len(text.encode()),
                contentOmitted=False,
                metrics={
                    'executorCallMs': 10,
                    'firstSampledTokenMs': 2,
                    'prefillMs': 2,
                    'generationMs': 6,
                    'prepareMs': 1,
                    'inputTokens': 7,
                    'outputTokens': 1,
                    'traceCallId': None,
                    'nativeSettings': {
                        'configuredThreads': 4,
                        'configuredBatchThreads': 4,
                        'batchTokens': 512,
                        'microBatchTokens': 256,
                        'configuredContextTokens': 512,
                        'engine': 'llama.cpp',
                        'backend': None,
                    },
                    'capacity': {'contextTokens': 512, 'contextRemaining': 505, 'effectiveMaxTokens': 8},
                },
            )
            if actual_text:
                row['responseText'] = text
            report['cases'].append(row)
        return report

    def score(self, reports, provider=False, session_metrics=None, recorded_provider=None):
        runs = [
            (f'candidate-{i}', self.pack_file, self.prepared['packSha256'], self.write(f'report-{i}.json', report))
            for i, report in enumerate(reports)
        ]
        return frozen.score(
            SimpleNamespace(
                pack=self.label_file,
                run=runs,
                classifier=None,
                classifier_sha256=None,
                vary='model',
                case_results=self.root / 'provider.json' if provider else None,
                session_metrics=session_metrics,
                recorded_provider=recorded_provider,
                output=None,
            )
        )

    def test_preparation_preserves_two_original_sources_and_never_copies_labels_or_replies(self):
        self.args.output, self.args.check = None, self.pack_file
        self.assertEqual(frozen.prepare(self.args), self.prepared)
        text = self.pack_file.read_text()
        self.assertNotIn('reviewed one', text)
        self.assertNotIn('Synthetic old reply', text)
        self.assertNotIn(str(self.root), text)
        a, b = self.pack['cases']
        self.assertEqual((a['sourceEventSeq'], b['sourceEventSeq']), (121, 121))
        self.assertNotEqual(a['sourceLinkSha256'], b['sourceLinkSha256'])
        self.assertEqual(a['request']['maxDuration'], {'secs': 2, 'nanos': 321})
        self.assertEqual(a['request']['stop'], ['X', 'Y'])
        self.args.seed = 0xFFFFFFFF
        with self.assertRaises(frozen.protocol.EvidenceError):
            frozen.prepare(self.args)

    def test_partially_committed_session_distinguishes_unknown_and_refuses_changed_source(self):
        report = self.report()
        report.update(
            state='interrupted',
            completed=1,
            elapsedMs=None,
            failure='worker_interrupted',
            pendingCase={k: self.pack['cases'][1][k] for k in ('id', 'requestSha256')},
        )
        report['cases'].pop()
        one = self.score([report])['sessions'][0]
        self.assertEqual((one['confirmedModelCalls'], one['knownCorrect'], one['unscored']), (1, 1, 1))
        self.assertEqual(one['cases'][1]['status'], 'submission-unconfirmed')
        report['cases'][0]['sourceLinkSha256'] = 'a' * 64
        with self.assertRaises(frozen.protocol.EvidenceError):
            self.score([report])

    def test_hashes_can_score_exact_text_without_exporting_a_fabricated_response(self):
        first, second = self.report(actual_text=False), self.report()
        result = self.score([first, second], provider=True)
        self.assertEqual(result['paired']['knownPairs'], 2)
        self.assertEqual(len(result['paired']['matchedExactTimingPairs']['generationMs']), 2)
        portable, rows = frozen.case_results.checked(json.loads((self.root / 'provider.json').read_bytes()))
        self.assertEqual(portable, self.labels)
        self.assertEqual(len(rows), 6)
        self.assertEqual({r['trial']['candidate'] for r in rows if r['axis'] == 'semanticQuality'}, {'candidate-1'})
        first['cases'][0]['metrics']['nativeSettings']['configuredThreads'] = 1
        matched = self.score([first, second])['paired']
        self.assertEqual(matched['knownPairs'], 2)
        self.assertEqual(matched['timingScopeExclusions'], {'different-execution-settings': 1})
        self.assertEqual([v['caseId'] for v in matched['matchedExactTimingPairs']['executorCallMs']], ['two'])
        second['device']['buildSha256'] = 'f' * 64
        self.assertFalse(self.score([first, second])['paired']['matchedExactTimingPairs']['executorCallMs'])

    def test_rejects_disclosure_measurement_and_terminal_contradictions(self):
        for field, value in [('responseText', None), ('rawReplySha256', 'f' * 64), ('contentOmitted', True)]:
            report = self.report()
            report['cases'][0][field] = value
            with self.subTest(field=field), self.assertRaises(frozen.protocol.EvidenceError):
                self.score([report])
        for field, value in [
            ('outputTokens', 17),
            ('inputTokens', 900),
            ('firstSampledTokenMs', 40),
            ('executorCallMs', None),
        ]:
            report = self.report()
            report['cases'][0]['metrics'][field] = value
            with self.subTest(field=field), self.assertRaises(frozen.protocol.EvidenceError):
                self.score([report])
        for key, value in [
            ('includeContent', False),
            ('cancelRequested', True),
            ('failure', 'load_error'),
            ('pendingCase', {'id': 'one', 'requestSha256': 'a' * 64}),
            ('contentOmissions', 1),
        ]:
            report = self.report()
            report[key] = value
            with self.subTest(field=key), self.assertRaises(frozen.protocol.EvidenceError):
                self.score([report])

    def test_scoring_withheld_coder_text_needs_no_guess(self):
        case = {'id': 'one', 'query': 'Choose.', 'label': {'kind': 'route', 'route': 'go'}}
        contract = {
            'mode': 'flow-route',
            'modelFields': None,
            'tools': ['flow.choose'],
            'routes': ['go'],
            'grammarSha256': 'a' * 64,
        }
        raw = '<tool_call>{"server":"flow","tool":"choose","args":{"route":"go"}}</tool_call>'
        row = {'finish': 'stop', 'rawReplySha256': frozen.compare.sha(raw.encode()), 'replyBytes': len(raw)}
        with patch.object(frozen.coder, 'classify', return_value=case['label']) as parser:
            self.assertEqual(frozen.assess_reply(case, contract, row, None, True), ('reply-withheld', None, None))
            parser.assert_not_called()
            kind, exact, _ = frozen.assess_reply(case, contract, dict(row, responseText=raw), None, True)
            self.assertEqual((kind, exact), ('route', True))
        forged = copy.deepcopy(self.pack)
        forged['cases'][0]['contract'] = None
        with self.assertRaises(frozen.protocol.EvidenceError):
            frozen.check_pack(forged, self.labels, self.prepared['casePackSha256'], None)

    def test_native_rows_require_their_preparation_and_a_consistent_token_timeline(self):
        changes = [
            lambda r: r['cases'][0].update(unexpected='discard me'),
            lambda r: r['cases'][0]['metrics'].update(outputTokens=0),
            lambda r: r['cases'][0]['metrics'].update(inputTokens=0),
            lambda r: r['cases'][0]['metrics'].update(prepareMs=10, prefillMs=10, generationMs=10),
            lambda r: r['cases'][0]['metrics'].update(traceCallId='a' * 32),
            lambda r: r['preparation'].update(tracePreparationId='a' * 32),
            lambda r: r['preparation'].update(weightVerifyMs=None, loadMs=None),
            lambda r: r.update(elapsedMs=12),
            lambda r: r.update(state='failed', failure='weight_verification_failed'),
        ]
        for number, mutate in enumerate(changes):
            report = self.report()
            mutate(report)
            with self.subTest(number=number), self.assertRaises(frozen.protocol.EvidenceError):
                self.score([report])

    def test_projects_one_archive_per_session_without_source_strings(self):
        first, second = self.report(), self.report(actual_text=False)
        first['cases'][0]['metrics'].update(
            executorCallMs=0, firstSampledTokenMs=0, prepareMs=None, prefillMs=0, generationMs=0,
        )
        destination = self.root / 'share-numeric'
        comparison = self.score([first, second], session_metrics=destination)
        archives = []
        for index, receipt in enumerate(comparison['sessionMetrics'], 1):
            self.assertEqual(receipt['file'], f'session-{index}.json')
            path = destination / receipt['file']
            raw = path.read_bytes()
            self.assertEqual(receipt['sha256'], frozen.compare.sha(raw))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for forbidden in ('reviewed one', 'Choose one.', 'candidate-0', 'x86_64', first['runId'], '"caseId"'):
                self.assertNotIn(forbidden.encode(), raw)
            archive = frozen.protocol.document(raw)
            self.assertIsNone(archive['hardware'])
            self.assertEqual(archive['reportSha256'], comparison['sessions'][index - 1]['reportSha256'])
            self.assertEqual(archive['cases'][0]['caseIdSha256'], frozen.compare.sha(b'one'))
            self.assertEqual(archive['cases'][0]['sourceLinkSha256'], self.pack['cases'][0]['sourceLinkSha256'])
            self.assertEqual(archive['cases'][0]['requestSha256'], self.pack['cases'][0]['requestSha256'])
            archives.append(archive)
        self.assertNotEqual(archives[0]['sessionIdSha256'], archives[1]['sessionIdSha256'])
        tags, metrics = frozen.frozen_metrics.metrics_and_pins(archives[0])
        self.assertEqual(tags['trollm.execution_platform'], 'linux')
        self.assertEqual(metrics['frozen_worker_weight_verify_ms'], 2)
        self.assertEqual(metrics['frozen_worker_load_ms'], 4)
        self.assertEqual(metrics['frozen_case_01_executor_call_ms'], 0)
        self.assertEqual(metrics['frozen_case_01_first_sampled_token_ms'], 0)
        self.assertNotIn('frozen_case_01_prepare_ms', metrics)
        self.assertEqual(metrics['frozen_case_02_reused-model'], 1)
        with self.assertRaises(FileExistsError):
            self.score([first], session_metrics=destination)
        self.assertEqual(len(list(destination.iterdir())), 2)
        duplicate = self.root / 'duplicates'
        with self.assertRaises(frozen.protocol.EvidenceError):
            self.score([first, first], session_metrics=duplicate)
        self.assertFalse(duplicate.exists())

    def test_projects_interrupted_and_pending_without_substitute_measurements(self):
        report = self.report()
        report.update(state='interrupted', elapsedMs=None, failure='worker_interrupted',
                      completed=0, cases=[], pendingCase={k: self.pack['cases'][0][k] for k in ('id', 'requestSha256')})
        destination = self.root / 'interrupt'
        self.score([report], session_metrics=destination)
        archive = frozen.protocol.document((destination / 'session-1.json').read_bytes())
        self.assertIsNone(archive['workerElapsedMs'])
        self.assertEqual([r['outcome'] for r in archive['cases']], ['submission-unconfirmed', 'missing'])
        self.assertEqual([r['assessment'] for r in archive['cases']], ['unknown', 'unknown'])
        self.assertEqual([r['metrics'] for r in archive['cases']], [{}, {}])
        report['pendingCase']['requestSha256'] = 'f' * 64
        tampered = self.root / 'tampered'
        with self.assertRaises(frozen.protocol.EvidenceError):
            self.score([report], session_metrics=tampered)
        self.assertFalse(tampered.exists())

    def test_projects_android_observations_without_identity_or_per_call_energy(self):
        report = self.report()
        report['executionPlatform'] = 'android'
        report['device'] = {k: 'private no-share device text' for k in frozen.compare_fitness.DEVICE_FIELDS}
        report['device'].update(applicationId='com.trollm.app.diagnostic', apkSha256='b' * 64,
                                androidSdk=35, revision='a' * 40)
        report['deviceSamples'] = [
            {'offsetMs': 0, 'processPssKiB': 100, 'thermalStatus': 0,
             'sensors': {'batteryCurrentMicroamperes': -700, 'thermalHeadroom': 0.125}},
            {'offsetMs': 25, 'processPssKiB': 200, 'thermalStatus': None,
             'sensors': {'batteryCurrentMicroamperes': 0, 'thermalHeadroom': 0.375}},
        ]
        report['hardwareProfile'] = {
            'format': 'trollm.android-hardware-profile.v1',
            'sampleCount': 2, 'firstOffsetMs': 0, 'lastOffsetMs': 25,
            'processCpuTimeMs': {
                'first': {'offsetMs': 0, 'value': 900},
                'last': {'offsetMs': 25, 'value': 900},
                'deltaMs': 0,
            },
            'thermalStatus': {k: {'offsetMs': 0, 'value': 0} for k in ('first', 'last', 'max')},
            'battery': {'energyCounterNanowattHours': {
                'first': {'offsetMs': 0, 'value': 80525000}, 'last': {'offsetMs': 25, 'value': 80426000},
            }},
        }
        destination = self.root / 'android'
        self.score([report], session_metrics=destination)
        raw = (destination / 'session-1.json').read_bytes()
        self.assertNotIn(b'private no-share device text', raw)
        archive = frozen.protocol.document(raw)
        tags, metrics = frozen.frozen_metrics.metrics_and_pins(archive)
        self.assertEqual(tags['trollm.execution_platform'], 'android')
        self.assertEqual(metrics['frozen_worker_process_cpu_observed_delta_ms'], 0)
        self.assertEqual(metrics['frozen_worker_process_pss_samples'], 2)
        self.assertEqual(metrics['frozen_worker_process_sampled_peak_pss_kib'], 200)
        self.assertEqual(metrics['frozen_worker_thermal_status_samples'], 1)
        self.assertEqual(metrics['frozen_worker_thermal_headroom_max'], 0.375)
        self.assertEqual(metrics['frozen_worker_whole_battery_current_min_ua'], -700)
        self.assertEqual(metrics['frozen_worker_whole_battery_current_max_ua'], 0)
        self.assertEqual(metrics['frozen_worker_whole_battery_energy_counter_endpoints'], 2)
        self.assertEqual(metrics['frozen_worker_whole_battery_remaining_energy_counter_first_nwh'], 80525000)
        self.assertEqual(metrics['frozen_worker_whole_battery_remaining_energy_counter_last_offset_ms'], 25)
        self.assertEqual(tags['trollm.device_profile_sha256'],
                         frozen.fingerprint(report['device']))
        self.assertIn('trollm.frozen_case_01_observed_settings_sha256', tags)

    def test_android_measurement_pins_keep_each_known_diagnostic_package(self):
        report = self.report()
        report['executionPlatform'] = 'android'
        report['device'] = dict.fromkeys(frozen.compare_fitness.DEVICE_FIELDS, '')
        report['device'].update(apkSha256='b' * 64, androidSdk=35, revision='a' * 40, model='synthetic')
        profiles = set()
        for index, package in enumerate(('com.trollm.app.diagnostic', 'com.trollm.app.diagnostic.trial',
                                         'com.trollm.app.diagnostic.rc')):
            with self.subTest(package=package):
                report['device']['applicationId'] = package
                destination = self.root / f'android-{index}'
                self.score([report], session_metrics=destination)
                archived = frozen.protocol.document((destination / 'session-1.json').read_bytes())
                self.assertEqual(archived['deviceProfileSha256'], frozen.fingerprint(report['device']))
                profiles.add(archived['deviceProfileSha256'])
        self.assertEqual(len(profiles), 3)
        report['device']['applicationId'] = 'com.trollm.app.diagnostic.rc.other'
        with self.assertRaisesRegex(frozen.protocol.EvidenceError, 'Invalid diagnostic APK provenance'):
            self.score([report])

    def test_recorded_provider_stage_pins_both_completed_files(self):
        destination = self.root / 'recorded-provider'
        report = self.report()
        exported = self.score([report], recorded_provider=destination)
        comparison = (destination / 'comparison.json').read_bytes()
        cases = (destination / 'case-results.json').read_bytes()
        self.assertEqual(frozen.protocol.document(comparison)['caseResultsSha256'], frozen.compare.sha(cases))
        self.assertEqual(exported['recordedProvider']['comparisonSha256'], frozen.compare.sha(comparison))
        with self.assertRaises(FileExistsError):
            self.score([report], recorded_provider=destination)
        self.assertEqual((destination / 'comparison.json').read_bytes(), comparison)
        failed = self.root / 'failed'
        with patch.object(frozen.protocol, 'write_new_private', side_effect=[None, OSError('storage failure')]):
            with self.assertRaises(OSError):
                self.score([report], recorded_provider=failed)
        self.assertFalse(failed.exists())
