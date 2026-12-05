"""Exercise reviewed replay from synthetic ordinary Android checkpoints."""

import copy
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import uuid

from .test_android_segments import bundle, document, segments, worker_archive
from .checkpoint import (BITNET_DIGEST, BITNET_MAX_CTX, MAX_JOURNAL_RETAINED, MAX_RECEIPTS, SOURCE_KIND,
                         check_source, checkpoint_source_requests)
from .compare import replay_input, sha
from .coder import coder_contract
from run_evidence import EvidenceError


PACK = '8' * 64
PROMPT = 'Fictional café prompt 🦊\n'


def native_event_bytes(event):
    # Mirror the EventLog envelope's insertion order in this synthetic fixture.
    envelope = ('ts', 'runId', 'seq', 'type')
    native_order = (*envelope, *sorted(event.keys() - set(envelope)))
    return b'{' + b','.join(segments.canonical(key) + b':' + segments.canonical(event[key])
                             for key in native_order) + b'}'


def checkpoint_document(root, installation, entry, prompt, *, slot='reasoner', grammar=None,
                        case_pack=None, case_id=None, **worker_archive_options):
    manifest_path = worker_archive(root / uuid.uuid4().hex, installation, entry, prompt, slot=slot, grammar=grammar,
                                   case_pack=case_pack, case_id=case_id, seq=4, **worker_archive_options)
    manifest = segments.document(manifest_path.read_bytes())

    def projection(name):
        return segments.document((manifest_path.parent / f'{name}-001.jsonl').read_bytes())

    def journal_row(event):
        event = dict(event, ts=1000, runId=manifest['runId'])
        return dict(originalSha256=sha(native_event_bytes(event)), redactedFields=0, event=event)

    main = projection('main')
    diagnostics = {'settings': {'engine': 'llama.cpp', 'configuredContextTokens': 2048}}
    original_event = journal_row(dict(main['data'], diagnostics=diagnostics))
    receipt = projection('receipts')['data']
    receipt['eventSha256'] = original_event['originalSha256']
    receipt['modelIo'].pop('format')
    receipt['diagnostics'] = copy.deepcopy(diagnostics)
    if case_id is not None:
        receipt['trialOutcome'] = ('response' if receipt['finishReason'] == 'stop' else
                                   'timeout' if receipt['finishReason'] == 'timeout' else 'error')
    records = [journal_row(dict(seq=1, type='run_started', plan='flow', sha256=entry)),
               journal_row(dict(seq=2, type='plan_loaded', plan='flow', sha256=entry)),
               journal_row(dict(seq=3, type='node_entered', plan='flow', node='step')),
               dict(original_event, redactedFields=main['redactedFields']),
               journal_row(dict(seq=5, type='run_ended', outcome='succeeded'))]
    content = {'format': 'trollm.model-call-capture.v1', 'runId': manifest['runId'], 'omittedCalls': 0,
               'calls': [projection('requests')['data']]}
    report = dict(format='trollm.android-diagnostic.v1', runId=manifest['runId'], workerId=manifest['workerId'],
                  flowSha256=entry, installationSha256=installation, resumedWorker=False, level='content',
                  workerState='succeeded', nativeRuntime='trollm-uniffi', workerElapsedMs=1000,
                  device={'manufacturer': 'Fixture', 'model': 'Fixture', 'socManufacturer': 'Fixture',
                          'socModel': 'Fixture', 'firmwareBuild': 'fixture', 'abi': 'arm64-v8a',
                          'applicationId': 'com.trollm.app.diagnostic', 'androidSdk': 35,
                          'apkSha256': 'b' * 64, 'revision': 'c' * 40},
                  models=[dict(manifest['models'][0], engine='llamaCpp', contextTokens=2048, temperature=0.2, topP=0.95)],
                  modelCalls=[receipt], omittedReceipts=0, contentCalls=1, omittedContentCalls=0,
                  deviceSamples=[], omittedDeviceSamples=0, deviceSampling={}, content=content,
                  journals={'main': {'state': 'complete', 'firstSequenceExclusive': 0, 'sourceLastSeq': 5,
                                     'omittedRecords': 0, 'records': records}, 'proxy': {'state': 'absent', 'records': []}})
    if case_pack is not None:
        report.update(casePackSha256=case_pack, evaluationCaseIds=[case_id])
    repin_capture(report)
    return report


def repin_capture(report):
    report['contentProvenance'] = dict(canonicalOriginalSha256=sha(segments.canonical(report['content'])),
                                       redactedFields=0, exactReplay=True)


def repin_event(report):
    row = report['journals']['main']['records'][3]
    row['originalSha256'] = report['modelCalls'][0]['eventSha256'] = sha(native_event_bytes(row['event']))


class CheckpointReplayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.flow = self.root / 'flow.tar'
        self.installation, self.entry, self.bundle_sha = bundle(self.flow)
        self.selection = self.root / 'selection.json'
        self.selection.write_bytes(document({'format': 'trollm.replay-requests.v1',
                                             'cases': [{'caseId': 'case', 'eventSeq': 4}]}))
        self.path = self.root / 'checkpoint.json'

    def fixture(self, **kwargs):
        return checkpoint_document(self.root, self.installation, self.entry, PROMPT, **kwargs)

    def replay(self, report, **kwargs):
        raw = document(report)
        self.path.write_bytes(raw)
        return checkpoint_source_requests({'case': PROMPT}, self.selection, self.path, kwargs.pop('pin', sha(raw)),
                                          self.flow, kwargs.pop('flow_sha', self.bundle_sha),
                                          case_pack_sha=kwargs.pop('case_pack_sha', PACK), **kwargs)

    def test_exact_fresh_checkpoint_with_original_failure_or_bounded_response(self):
        for options, finish in (({}, 'stop'), ({'finish': 'length'}, 'length'),
                                ({'finish': 'timeout'}, 'timeout'), ({'failed': True}, None)):
            with self.subTest(finish=finish):
                report = self.fixture(**options)
                requests, source = self.replay(report)
                self.assertEqual(requests['case'][1]['prompt'], PROMPT)
                self.assertEqual(source['kind'], SOURCE_KIND)
                self.assertEqual(source['checkpointSha256'], sha(self.path.read_bytes()))
                self.assertEqual(source['contentCanonicalSha256'], report['contentProvenance']['canonicalOriginalSha256'])
                self.assertEqual(source['casePackSha256'], PACK)
                link = source['cases']['case']
                self.assertEqual(link['sourceFinishReason'], finish)
                self.assertEqual(link['sourceCallFailed'], finish is None)
                self.assertEqual(link['sourceResponseSha256'] is None, finish is None)
                self.assertEqual(link['eventSha256'], report['modelCalls'][0]['eventSha256'])
                self.assertEqual(link['planSha256'], self.entry)
                self.assertEqual(link['recordedModelSha256'], report['models'][0]['modelSha256'])
                self.assertNotEqual(link['eventSha256'], link['eventProjectionSha256'])
                self.assertNotIn('journalSha256', source)
                self.assertNotIn('segmentManifestSha256', source)
                self.assertNotIn('workerId', source)
                self.assertEqual(source['workerSha256'], segments.digest(report['workerId']))
                self.assertEqual(source['runSha256'], segments.digest(report['runId']))
                self.assertNotIn('Synthetic old reply', str(source))
                check_source(source, {'case'}, case_pack_sha=PACK, slot='reasoner')

    def test_replay_accepts_known_diagnostic_packages_and_pins_original_bytes(self):
        report = self.fixture()
        original_pin = sha(document(report))
        for package in ('com.trollm.app.diagnostic', 'com.trollm.app.diagnostic.trial',
                        'com.trollm.app.diagnostic.rc', 'com.trollm.app'):
            with self.subTest(package=package):
                report['device']['applicationId'] = package
                _, source = self.replay(report)
                self.assertEqual(source['checkpointSha256'], sha(document(report)))
                self.assertEqual(source['apkSha256'], report['device']['apkSha256'])
        with self.assertRaisesRegex(EvidenceError, 'checkpoint fingerprint'):
            self.replay(report, pin=original_pin)
        report['device']['applicationId'] = 'com.trollm.app.diagnostic.rc.other'
        with self.assertRaisesRegex(EvidenceError, 'diagnostic build pin'):
            self.replay(report)

    def test_resume_and_bounded_projection_with_original_interval(self):
        report = self.fixture()
        main = report['journals']['main']
        resume, model, terminal = main['records'][2:]
        resume['event'] = {key: resume['event'][key] for key in ('runId', 'seq', 'ts')} | {'type': 'resumed'}
        report['resumedWorker'] = True
        main.update(firstSequenceExclusive=2, records=[resume, model], state='bounded', omittedRecords=1)
        chosen, source = self.replay(report)
        self.assertEqual(chosen['case'][0], 4)
        self.assertTrue(source['resumedWorker'])
        self.assertEqual(source['coverage']['main']['omittedRecords'], 1)
        report['resumedWorker'] = False
        with self.assertRaisesRegex(EvidenceError, 'worker start'):
            self.replay(report)
        report['resumedWorker'] = True
        main.update(records=[model, terminal])
        with self.assertRaisesRegex(EvidenceError, 'retained resume marker'):
            self.replay(report)

    def test_explicit_omission_of_an_unselected_request(self):
        report = self.fixture()
        scope = report['journals']['main']
        duplicate = copy.deepcopy(scope['records'][3])
        duplicate['event'].update(seq=5, modelCallOrdinal=2)
        duplicate['originalSha256'] = 'a' * 64
        receipt = copy.deepcopy(report['modelCalls'][0])
        receipt.update(seq=5, modelCallOrdinal=2, eventSha256=duplicate['originalSha256'])
        report['modelCalls'].append(receipt)
        scope['records'][4]['event']['seq'] = scope['sourceLastSeq'] = 6
        scope['records'].insert(4, duplicate)
        report['content']['omittedCalls'] = report['omittedContentCalls'] = 1
        repin_capture(report)
        _, source = self.replay(report)
        self.assertEqual(source['coverage']['requests'], {'records': 1, 'omittedRecords': 1})
        self.assertEqual(source['coverage']['receipts'], {'records': 2, 'omittedRecords': 0})
        self.selection.write_bytes(document({'format': 'trollm.replay-requests.v1',
                                             'cases': [{'caseId': 'case', 'eventSeq': 5}]}))
        with self.assertRaisesRegex(EvidenceError, 'complete evidence join'):
            self.replay(report)

    def test_omitted_receipts_follow_the_native_retained_prefix(self):
        report = self.fixture()
        scope = report['journals']['main']
        terminal = scope['records'].pop()
        first = scope['records'][-1]
        receipt = report['modelCalls'][0]
        for offset in range(1, MAX_RECEIPTS + 1):
            seq = first['event']['seq'] + offset
            event = dict(first['event'], seq=seq, modelCallOrdinal=offset + 1)
            pin = sha(native_event_bytes(event))
            scope['records'].append(dict(first, event=event, originalSha256=pin))
            report['modelCalls'].append(dict(receipt, seq=seq, modelCallOrdinal=offset + 1, eventSha256=pin))
        terminal['event']['seq'] = scope['sourceLastSeq'] = scope['records'][-1]['event']['seq'] + 1
        scope['records'].append(terminal)
        report['omittedReceipts'] = 1
        report['content']['omittedCalls'] = report['omittedContentCalls'] = MAX_RECEIPTS
        repin_capture(report)
        beyond_limit = report['modelCalls'].pop()
        self.replay(report)
        report['modelCalls'][-1] = beyond_limit
        with self.assertRaisesRegex(EvidenceError, 'interrupt the retained model-call prefix'):
            self.replay(report)

    def test_checkpoint_and_other_inputs_are_exclusive(self):
        report = self.fixture()
        self.path.write_bytes(document(report))
        values = dict(requests=self.selection, checkpoint=self.path, checkpoint_sha256=sha(self.path.read_bytes()),
                      journal=None, capture=None, segments=None, segments_sha256=None, worker_sources=None,
                      flow=self.flow, flow_sha256=self.bundle_sha)
        self.assertEqual(replay_input(SimpleNamespace(**values), {'case': PROMPT}, case_pack_sha=PACK)[1]['kind'], SOURCE_KIND)
        for conflicting in ('journal', 'capture', 'segments', 'segments_sha256', 'worker_sources'):
            with self.subTest(conflicting=conflicting), self.assertRaises(EvidenceError):
                replay_input(SimpleNamespace(**(values | {conflicting: self.path})), {'case': PROMPT}, case_pack_sha=PACK)
        for missing in ('requests', 'checkpoint', 'checkpoint_sha256'):
            with self.subTest(missing=missing), self.assertRaises(EvidenceError):
                replay_input(SimpleNamespace(**(values | {missing: None})), {'case': PROMPT}, case_pack_sha=PACK)

    def test_refuses_tampered_or_incomplete_evidence(self):
        report = self.fixture()
        with self.assertRaisesRegex(EvidenceError, 'checkpoint fingerprint'):
            self.replay(report, pin='0' * 64)
        with self.assertRaisesRegex(EvidenceError, 'bundle digest'):
            self.replay(report, flow_sha='0' * 64)
        for field, value, denial in (
            ('flowSha256', '0' * 64, 'entry-flow'), ('installationSha256', '0' * 64, 'exact installation'),
            ('omittedContentCalls', 1, 'capture totals'), ('workerId', 'wrong', 'worker, run or installation'),
            ('level', 'receipts', 'ordinary Android content'), ('workerState', 'paused', 'worker state'),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(EvidenceError, denial):
                self.replay(report | {field: value})
        for mutate, repin, denial in (
            (lambda doc: doc['contentProvenance'].update(redactedFields=1, exactReplay=False), False, 'exact unredacted'),
            (lambda doc: doc['contentProvenance'].update(canonicalOriginalSha256='0' * 64), False, 'capture fingerprint'),
            (lambda doc: doc['content']['calls'][0].pop('responseText'), True, 'omits the original response field'),
            (lambda doc: doc['content']['calls'][0].update(responseText=None), True, 'request and numerical receipt'),
            (lambda doc: doc['content']['calls'][0]['request'].update(maxTokens=27), True, 'request and numerical receipt'),
            (lambda doc: doc['content']['calls'][0]['request'].update(grammarGbnf='root ::= "x"'), True, 'request and numerical receipt'),
            (lambda doc: doc['content']['calls'][0]['request'].update(stop=['two', 'one']), True, 'request and numerical receipt'),
            (lambda doc: doc['content']['calls'][0]['request'].update(maxDuration=None), True, 'request and numerical receipt'),
            (lambda doc: doc['modelCalls'][0].update(eventSha256='0' * 64), False, 'receipt fingerprint'),
            (lambda doc: doc['modelCalls'].extend(doc['modelCalls']), False, 'duplicated'),
            (lambda doc: doc['journals']['main']['records'].pop(1), False, 'unexplained sequence gaps'),
            (lambda doc: doc['journals']['main']['records'][3].update(redactedFields=1), False, 'complete evidence join'),
            (lambda doc: doc['models'].extend(doc['models']), False, 'Duplicate checkpoint model slot'),
            (lambda doc: doc['modelCalls'][0]['diagnostics']['settings'].update(configuredContextTokens=4096), False, 'receipt diagnostics'),
            (lambda doc: doc['models'][0].update(contextTokens=4096), False, 'configured model'),
        ):
            with self.subTest(denial=denial), self.assertRaisesRegex(EvidenceError, denial):
                altered = copy.deepcopy(report)
                mutate(altered)
                if repin:
                    repin_capture(altered)
                self.replay(altered)

    def test_original_diagnostics_constrain_receipt_and_inventory(self):
        report = self.fixture()
        event = report['journals']['main']['records'][3]['event']
        receipt = report['modelCalls'][0]
        event.update(tokensIn=100, tokensOut=10, ms=25,
                     capacity={'contextTokens': 2048, 'contextRemaining': 1024, 'effectiveMaxTokens': 14})
        receipt.update({key: copy.deepcopy(event[key]) for key in ('tokensIn', 'tokensOut', 'ms', 'capacity')})
        event['diagnostics'].update(prefillMs=11, prepareMs=0, traceCallId='d' * 32, preparationAsync=False)
        receipt['diagnostics'].update(prefillMs=11, prepareMs=0, traceCallId='d' * 32)
        event['diagnostics']['settings'].update(configuredThreads=-1, backend='cpu', microBatchTokens=128)
        receipt['diagnostics']['settings'].update(configuredThreads=None, backend='cpu', microBatchTokens=128)
        repin_event(report)
        self.replay(report)
        for edit in (lambda altered: altered['modelCalls'][0].update(tokensIn=True),
                     lambda altered: altered['modelCalls'][0]['diagnostics'].update(prefillMs=None),
                     lambda altered: altered['modelCalls'][0]['diagnostics'].update(preparationAsync=None),
                     lambda altered: altered['modelCalls'][0]['diagnostics'].update(traceCallId='f' * 32),
                     lambda altered: altered['modelCalls'][0]['diagnostics']['settings'].update(backend=None),
                     lambda altered: altered['modelCalls'][0]['capacity'].update(effectiveMaxTokens=0)):
            altered = copy.deepcopy(report)
            edit(altered)
            with self.assertRaisesRegex(EvidenceError, 'receipt diagnostics'):
                self.replay(altered)
        report['models'][0].update(engine='bitnet', modelSha256=BITNET_DIGEST, contextTokens=BITNET_MAX_CTX)
        receipt['diagnostics']['settings'].update(engine='bitnet-i2s', configuredContextTokens=BITNET_MAX_CTX)
        with self.assertRaisesRegex(EvidenceError, 'receipt diagnostics'):
            self.replay(report)
        event['diagnostics']['settings'].update(engine='bitnet-i2s', configuredContextTokens=BITNET_MAX_CTX)
        repin_event(report)
        self.replay(report)
        for settings in ({'contextTokens': BITNET_MAX_CTX + 1}, {'modelSha256': '9' * 64}, {'engine': 'llamaCpp'}):
            altered = copy.deepcopy(report)
            altered['models'][0].update(settings)
            with self.assertRaisesRegex(EvidenceError, 'BitNet model asset or context'):
                self.replay(altered)

    def test_failed_call_and_older_projection_without_diagnostics(self):
        report = self.fixture(failed=True)
        event = report['journals']['main']['records'][3]['event']
        event['diagnostics'] = None
        report['modelCalls'][0]['diagnostics'] = {'settings': {'engine': None, 'configuredContextTokens': None}}
        repin_event(report)
        self.replay(report)
        report['modelCalls'][0].pop('diagnostics')
        self.replay(report)

    def test_original_event_raw_fingerprint_covers_attempt_identity_and_timestamp(self):
        report = self.fixture()
        self.replay(report)
        for change in (lambda event: event.update(ts=1001),
                       lambda event: event['attemptContext'].update(epoch='different-attempt')):
            altered = copy.deepcopy(report)
            change(altered['journals']['main']['records'][3]['event'])
            with self.assertRaisesRegex(EvidenceError, 'original native event fingerprint'):
                self.replay(altered)
        report['journals']['main']['records'][3]['event']['unrecognizedMeasurement'] = 0.2
        repin_event(report)
        with self.assertRaisesRegex(EvidenceError, 'lossless native event encoding'):
            self.replay(report)

    def test_retained_byte_caps_and_impossible_resumed_prefix(self):
        report = self.fixture()
        scope = report['journals']['main']
        scope['records'][2]['event']['fixture'] = 'x' * MAX_JOURNAL_RETAINED
        with self.assertRaisesRegex(EvidenceError, 'native retained byte bound'):
            self.replay(report)
        scope['records'][2]['event'].pop('fixture')
        report['resumedWorker'] = True
        model, terminal = scope['records'][3:]
        terminal['event'].update(type='resumed')
        report['workerState'] = 'running'
        scope.update(firstSequenceExclusive=3, records=[model, terminal])
        with self.assertRaisesRegex(EvidenceError, 'before any possible resume marker'):
            self.replay(report)

    def test_retained_proof_rejects_impossible_model_positions_and_duplicate_attempts(self):
        _, source = self.replay(self.fixture())
        excess = copy.deepcopy(source)
        for name in ('receipts', 'requests'):
            excess['coverage'][name]['records'] = 4
        with self.assertRaisesRegex(EvidenceError, 'model omission counts'):
            check_source(excess, {'case'})

        for name in ('receipts', 'requests'):
            source['coverage'][name]['records'] = 2
        source['cases']['second'] = dict(source['cases']['case'], eventSeq=5)
        with self.assertRaisesRegex(EvidenceError, 'call attribution'):
            check_source(source, {'case', 'second'})

    def test_installed_case_mapping_and_coder_contract(self):
        setup = {'format': 'trollm.flow-setup.v1', 'diagnosticEvaluation': {
            'casePackSha256': PACK, 'casesByTask': {'answer': 'case'},
        }}
        self.installation, self.entry, self.bundle_sha = bundle(self.flow, 'coder', routed='flow-route', setup=setup)
        grammar = 'root ::= "test"'
        report = self.fixture(slot='coder', grammar=grammar, case_pack=PACK, case_id='case')
        select = lambda _case, *contract: coder_contract(*contract)
        chosen, source = self.replay(report, slot='coder', check_task=select)
        self.assertEqual(chosen['case'][1]['grammarGbnf'], grammar)
        self.assertEqual(source['cases']['case']['sourceCaseId'], 'case')
        with self.assertRaisesRegex(EvidenceError, 'original checkpoint case-pack pin'):
            self.replay(report, slot='coder', check_task=select, case_pack_sha='0' * 64)
        report['evaluationCaseIds'] = ['elsewhere']
        with self.assertRaisesRegex(EvidenceError, 'installed task mapping'):
            self.replay(report, slot='coder', check_task=select)
        report = self.fixture(slot='coder', grammar=grammar, case_pack=PACK, case_id='case', ordinal=2)
        with self.assertRaisesRegex(EvidenceError, 'first model call'):
            self.replay(report, slot='coder', check_task=select)


if __name__ == '__main__':
    unittest.main()
