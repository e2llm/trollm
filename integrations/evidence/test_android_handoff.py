import copy
import hashlib
import io
import tarfile
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

import android_trials
import candidate
import protocol


def sha(data):
    return hashlib.sha256(data).hexdigest()


class AndroidHandoff(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.pack={'format':protocol.PACK,'id':'test','cases':[{'id':'c1','scenario':'one','rubric':'exact-text',
                                                              'query':'Choose one.', 'reference':'One.'}]}
        self.pack_path=self.write('cases.json',self.pack)
        self.digest=protocol.load_pack(self.pack_path)[1]
        self.weights=self.root/'local.gguf'; self.weights.write_bytes(b'GGUFsynthetic-test-file')
        pin=sha(self.weights.read_bytes())
        self.model={'label':'test','sha256':pin,'sizeBytes':self.weights.stat().st_size,'url':'urn:sha256:'+pin,
                    'ctx':512,'temperature':0.0,'topP':1.0}
        self.args=SimpleNamespace(pack=self.pack_path,model=self.write('model.json',self.model),weights=self.weights,
                                  output=self.root/'handoff',journal=None,capture=None,requests=None,original_bundle=None,
                                  original_bundle_sha256=None,conversion_report=None)
        q=self.pack['cases'][0]['query']
        self.call={'caseId':'c1','eventSha256':'1'*64,'seq':5,'requestPromptSha256':sha(q.encode()),
                   'requestPromptUtf8Bytes':len(q),'grammarSha256':None,'slotSha256':sha(b'reasoner'),
                   'trialOutcome':'response','failed':False,'ms':5,'tokensIn':8,'tokensOut':1,'diagnostics':{},
                   'modelIo':{'maxTokens':32,'maxDuration':{'secs':30,'nanos':0},'stopSha256':[],
                              'firstSampledTokenMs':0,'response':{'sha256':sha(b'One.'),'utf8Bytes':4}}}
        self.doc={'format':'trollm.android-diagnostic.v1','runId':'39076204-c9e2-4dc8-93fd-073618c7d283',
                  'workerId':'b512c1ab-668e-4b80-9fbf-aa2acc587b12','flowSha256':'2'*64,'level':'content',
                  'casePackSha256':self.digest,'evaluationCaseIds':['c1'],'device':{'revision':'1'*40,'apkSha256':'1'*64,
                  'manufacturer':'Scripted','model':'Fixture','androidSdk':35,
                  'applicationId':'com.trollm.app.diagnostic'},'models':[{'slotSha256':sha(b'reasoner'),
                  'modelSha256':pin,'engine':'llamaCpp','contextTokens':512,'temperature':0,'topP':1}],
                  'modelCalls':[self.call],'deviceSamples':[{'offsetMs':5,'processPssKiB':12,'thermalStatus':2}],
                  'omittedReceipts':0,'omittedContentCalls':0,'omittedDeviceSamples':0}
        self.doc['content']={'format':'trollm.model-call-capture.v1','runId':self.doc['runId'],'omittedCalls':0,'calls':[
            {'eventSeq':5,'request':{'prompt':q,'grammarGbnf':None,'maxTokens':32,'maxDuration':{'secs':30,'nanos':0},
             'stop':[]},'responseText':'One.'}]}

    def write(self,name,value):
        p=self.root/name;p.write_bytes(protocol.canonical(value));return p

    def project(self, handoff=None):
        return android_trials.project(self.pack,self.digest,[self.write('checkpoint.json',self.doc)],
                                      'candidate',1,'fixture',handoff)

    def checked_candidate(self):
        record, archive = candidate.build_record(self.pack, self.digest, self.model, None,
                                                 {'kind':'authored-case-prompts'})
        self.doc.update(flowSha256=record['entryFlowSha256'], installationSha256=record['installationSha256'])
        task, expected = dict(candidate.case_requests(self.pack, record))['c1']
        self.call.update(taskRefSha256=sha(task.encode()), nodeSha256=sha(task.encode()), finishReason='stop')
        self.call['modelIo'].update(maxTokens=expected['maxTokens'], maxDuration=copy.deepcopy(expected['maxDuration']))
        self.doc['content']['calls'][0]['request'] = expected
        return record, archive

    def test_handoff_requires_actual_installation_and_rejects_a_swapped_registry(self):
        handoff, archive = self.checked_candidate()
        envelope, summary = self.project(handoff)
        self.assertTrue(summary['candidateHandoffChecked'])
        self.assertEqual(summary['coverage']['candidateRequestBoundsChecked'], 1)
        self.assertEqual(summary['scores']['candidates']['candidate']['correct'], 1)
        self.assertEqual(envelope['observations'][0]['trial']['installationSha256'], handoff['installationSha256'])

        # The raw entry plan and its digest are identical. The alternate installed
        # manifest verifies a different registry under the same task ID.
        with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
            manifest = protocol.document(bundle.extractfile('manifest.json').read())
            registry = manifest['taskRegistry']
            alternate = bundle.extractfile(registry).read() + b'\n# alternate reviewed registry\n'
            self.assertEqual(sha(bundle.extractfile(manifest['entryFlow']).read()), handoff['entryFlowSha256'])
        next(item for item in manifest['files'] if item['path'] == registry)['sha256'] = sha(alternate)
        self.doc['installationSha256'] = sha(protocol.canonical(manifest))
        with self.assertRaisesRegex(protocol.EvidenceError, 'installation differs'):
            self.project(handoff)

        del self.doc['installationSha256']
        with self.assertRaisesRegex(protocol.EvidenceError, 'legacy checkpoint'):
            self.project(handoff)
        self.assertEqual(self.project()[1]['coverage']['legacyEntryPlanOnlyCheckpoints'], 1)

    def test_checkpoint_groups_require_the_same_known_diagnostic_application(self):
        handoff, _ = self.checked_candidate()
        for package in ('com.trollm.app', 'com.trollm.app.diagnostic',
                        'com.trollm.app.diagnostic.trial', 'com.trollm.app.diagnostic.rc'):
            with self.subTest(package=package):
                self.doc['device']['applicationId'] = package
                self.assertEqual(self.project(handoff)[1]['observedTrials'], 1)
        first = self.write('first.json', self.doc)
        second = copy.deepcopy(self.doc)
        second['workerId'] = 'e47a30d4-4b40-45b9-bca9-f89c72a1917f'
        second['device']['applicationId'] = 'com.trollm.app.diagnostic.trial'
        second = self.write('second.json', second)
        with self.assertRaisesRegex(protocol.EvidenceError, 'different runs or builds'):
            android_trials.project(self.pack, self.digest, [first, second], 'candidate', 1, 'fixture', handoff)
        self.doc['device']['applicationId'] = 'com.trollm.app.diagnostic.rc.other'
        with self.assertRaisesRegex(protocol.EvidenceError, 'diagnostic application identity'):
            self.project(handoff)

    def test_handoff_cross_checks_available_journal_projection(self):
        handoff, _ = self.checked_candidate()
        task, _ = dict(candidate.case_requests(self.pack, handoff))['c1']
        event = {k:copy.deepcopy(self.call[k]) for k in (
            'seq', 'requestPromptSha256', 'requestPromptUtf8Bytes', 'grammarSha256',
            'failed', 'finishReason', 'modelIo',
        )}
        event.update(type='model_call', runId=self.doc['runId'], taskRef=task, node=task, slot='reasoner')
        self.call['eventSha256'] = sha(protocol.canonical(event))
        self.doc['journals'] = {'main':{'records':[
            {'originalSha256':self.call['eventSha256'], 'event':event},
        ]}}
        self.assertEqual(self.project(handoff)[1]['coverage']['journalProjectionLinksChecked'], 1)
        event['modelIo']['maxTokens'] = 32
        with self.assertRaisesRegex(protocol.EvidenceError, 'Journal event projection'):
            self.project(handoff)

    def test_handoff_checks_receipt_bounds_even_without_shareable_text(self):
        handoff, _ = self.checked_candidate()
        self.doc.pop('content')
        self.assertEqual(self.project(handoff)[1]['coverage']['candidateRequestBoundsChecked'], 1)
        original = copy.deepcopy(self.call)
        mutations = [
            ('maxTokens', 63), ('maxDuration', {'secs':119,'nanos':0}),
            ('maxDuration', {'secs':120,'nanos':1}), ('stopSha256', ['b'*64]),
        ]
        for key, value in mutations:
            self.call['modelIo'] = {**original['modelIo'], key:value}
            with self.subTest(key=key, value=value), self.assertRaisesRegex(protocol.EvidenceError, 'request bounds'):
                self.project(handoff)
        self.call.update(original, nodeSha256='c'*64)
        with self.assertRaisesRegex(protocol.EvidenceError, 'different candidate task or node'):
            self.project(handoff)
        self.call.update(original, diagnostics={'settings':{'configuredContextTokens':513}})
        with self.assertRaisesRegex(protocol.EvidenceError, 'Measured native model settings'):
            self.project(handoff)

    def test_offline_candidate_archive_is_verified_and_excludes_reference(self):
        record=candidate.create(self.args)
        self.assertEqual(candidate.verify(self.args.output),record)
        import tarfile
        with tarfile.open(self.args.output/'flow.tar') as tar:
            prompt=tar.extractfile('prompts/case-001.md').read()
        self.assertEqual(prompt,b'Choose one.')
        other=copy.deepcopy(self.model);other['url']='urn:sha256:'+'0'*64
        with self.assertRaises(protocol.EvidenceError):candidate.model_descriptor(self.write('bad.json',other),self.weights)
        (self.args.output/'flow.tar').write_bytes(b'changed')
        with self.assertRaises(protocol.EvidenceError):candidate.verify(self.args.output)

    def test_verified_text_and_android_sample_boundaries(self):
        env,obs=self.project()
        self.assertEqual(obs['scores']['candidates']['candidate']['correct'],1)
        self.assertEqual(obs['coverage']['exactFingerprintMatches'],1)
        self.assertEqual(obs['thermalStatusSamples'],{2:1})
        self.assertEqual(env['observations'][-1]['data']['metrics'],{'peakPssBytes':12288})

    def test_redacted_or_omitted_content_does_not_invent_an_answer(self):
        self.doc['content']['calls'][0]['responseText']='[redacted]'
        env,summary=self.project()
        self.assertFalse(any(r['axis']=='semanticQuality' for r in env['observations']))
        self.assertEqual(summary['coverage']['responsesWithoutShareableText'],1)
        self.assertEqual(summary['coverage']['exactFingerprintMatches'],1)
        self.doc.pop('content')
        self.assertEqual(self.project()[1]['scores']['trialCoverage']['candidate']['withoutSemanticOutcome'],1)

    def test_unpinned_slot_is_an_observation_only(self):
        self.doc['models']=[]
        envelope,summary=self.project()
        self.assertNotIn('semanticQuality',{r['axis'] for r in envelope['observations']})
        self.assertEqual(summary['coverage']['unknownModelSlot'],1)

    def test_contradictory_original_model_event_is_refused(self):
        self.doc['journals']={'main':{'records':[{'originalSha256':self.call['eventSha256'],'event':{
            'runId':self.doc['runId'],'type':'model_call','seq':5,'finishReason':'timeout',
            'requestPromptSha256':self.call['requestPromptSha256']}}]}}
        with self.assertRaises(protocol.EvidenceError):self.project()

    def test_changing_effective_bounds_changes_root_installation_identity(self):
        bounds={'c1':[32,30]}
        one,_=candidate.build_record(self.pack,self.digest,self.model,bounds,{'kind':'authored-case-prompts'})
        two,_=candidate.build_record(self.pack,self.digest,self.model,{'c1':[31,30]},{'kind':'authored-case-prompts'})
        self.assertNotEqual(one['entryFlowSha256'],two['entryFlowSha256'])
        self.assertNotEqual(one['installationSha256'],two['installationSha256'])

    def test_mismatched_prompt_is_refused(self):
        self.call['requestPromptSha256']='b'*64
        with self.assertRaises(protocol.EvidenceError):self.project()


if __name__=='__main__':
    unittest.main()
