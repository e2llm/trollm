import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from . import coder, compare

import compare_fitness
import providers


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.query = 'Choose between A and B.\n'
        self.request = dict(prompt=self.query, grammarGbnf='root ::= "A" | "B"', maxTokens=3,
                            maxDuration={'secs': 2, 'nanos': 13}, stop=['?!', '!'])
        self.pack = self.write('cases.json', {
            'format': compare.protocol.PACK, 'id': 'synthetic',
            'cases': [dict(id='first', scenario='choice', query=self.query, reference='B', rubric='exact-text')],
        })
        self.selection = self.write('requests.json', {
            'format': compare.FORMAT, 'cases': [dict(caseId='first', eventSeq=3)],
        })
        self.capture = self.write('capture.json', dict(
            format='trollm.model-call-capture.v1', runId='synthetic', omittedCalls=0,
            calls=[dict(eventSeq=3, request=self.request, responseText='original-separate')]))
        self.plan = json.dumps(dict(id='flow', nodes={'step': dict(kind='task', taskRef='advise')})).encode()
        self.bundle = self.write_bundle()
        prompt, grammar = compare.digest(self.query), compare.digest(self.request['grammarGbnf'])
        receipt = dict(format='trollm.model-io.v1', firstSampledTokenMs=None,
                       maxTokens=self.request['maxTokens'], maxDuration=self.request['maxDuration'],
                       stopSha256=[compare.digest(stop) for stop in self.request['stop']],
                       response=dict(utf8Bytes=17, sha256=compare.digest('original-separate')))
        self.events = [
            dict(type='run_started', plan='flow', sha256=compare.sha(self.plan)),
            dict(type='plan_loaded', plan='flow', sha256=compare.sha(self.plan)),
            dict(type='model_call', node='step', slot='reasoner', taskRef='advise', failed=False, modelCallOrdinal=1,
                 attemptContext=dict(attempt=1, epoch='capture', plan='flow', node='step', frameDepth=1),
                 requestPromptSha256=prompt, grammarSha256=grammar,
                 requestPromptUtf8Bytes=len(self.query.encode()), modelIo=receipt),
        ]
        self.journal = self.write_journal()

    def write(self, name, value):
        path = self.root / name
        path.write_bytes(json.dumps(value).encode())
        return path

    def write_journal(self):
        path = self.root / 'events.jsonl'
        path.write_text(''.join(json.dumps(dict(event, runId='synthetic', seq=seq, ts=seq)) + '\n'
                                for seq, event in enumerate(self.events, 1)))
        return path

    def write_bundle(self, tools=None, child=None, task=None, *, registry="tasks.yaml", prompts=None):
        files = {
            'flow.flow.yaml': self.plan,
            registry: json.dumps(dict(schemaVersion='ledger.task-registry.v1', tasks={
                'advise': dict(model='reasoner', tools=[] if tools is None else tools) if task is None else task,
            })).encode(),
        }
        if child is not None:
            files['child.flow.yaml'] = child
        if prompts:
            files.update(prompts)
        files['manifest.json'] = json.dumps(dict(
            format='trollm.flow-bundle.v1', entryFlow='flow.flow.yaml', taskRegistry=registry,
            files=[dict(path=name, sha256=compare.sha(contents)) for name, contents in files.items()])).encode()
        path = self.root / 'flow.tar'
        with tarfile.open(path, 'w') as bundle:
            for name, content in files.items():
                header = tarfile.TarInfo(name)
                header.size = len(content)
                bundle.addfile(header, io.BytesIO(content))
        return path

    def verified(self, query=None):
        return compare.source_requests({'first': self.query if query is None else query}, self.selection,
                                       self.journal, self.capture, self.bundle, compare.sha(self.bundle.read_bytes()))

    def options(self, probe=None, **overrides):
        candidates = []
        for who, data in [('base', b'GGUF-ref'), ('alternate', b'GGUF-other')]:
            model = self.root / (who + '.gguf')
            model.write_bytes(data)
            candidates.append([who, model, compare.sha(data), probe or self.root / 'unopened-probe', 'scripted-test'])
        return argparse.Namespace(**(dict(
            pack=self.pack, requests=self.selection, journal=self.journal, capture=self.capture,
            flow=self.bundle, flow_sha256=compare.sha(self.bundle.read_bytes()), candidate=candidates,
            context_tokens=2048, temperature=0.0, top_p=1.0, seed=42, repeat=1, watchdog_seconds=5,
            progress=False, retain_partial=True, output=self.root / 'output',
        ) | overrides))

    def suffix_options(self, raw, **overrides):
        path = self.root / 'suffix.txt'
        path.write_bytes(raw)
        return dict(prompt_suffix=path, prompt_suffix_sha256=compare.sha(raw)) | overrides

    def test_requires_exact_prompt_and_verified_stops(self):
        requests, proof = self.verified()
        self.assertEqual(requests, {'first': (3, self.request)})
        self.assertEqual(proof['coverage']['verifiedRequests'], 1)
        with self.assertRaisesRegex(compare.EvidenceError, 'differs from the labelled'):
            self.verified(self.query.rstrip())
        capture = json.loads(self.capture.read_bytes())
        capture['calls'][0]['request']['stop'].reverse()
        self.write('capture.json', capture)
        with self.assertRaisesRegex(compare.EvidenceError, 'stop list'):
            self.verified()

    def test_rejects_a_tool_grant_or_a_different_slot(self):
        self.write_bundle(['local.calculate'])
        with self.assertRaisesRegex(compare.EvidenceError, 'tool-free reasoner'):
            self.verified()
        self.write_bundle()
        self.events[2]['slot'] = 'coder'
        self.write_journal()
        with self.assertRaisesRegex(compare.EvidenceError, 'tool-free reasoner'):
            self.verified()

    def test_attributes_duplicate_node_names_to_the_recorded_frame(self):
        child = json.dumps(dict(id='nested', nodes={'step': dict(kind='task', taskRef='other')})).encode()
        self.write_bundle(child=child)
        self.events.insert(2, dict(type='plan_loaded', plan='nested', sha256=compare.sha(child)))
        self.write_journal()
        self.write('requests.json', {'format': compare.FORMAT, 'cases': [dict(caseId='first', eventSeq=4)]})
        capture = json.loads(self.capture.read_bytes())
        capture['calls'][0]['eventSeq'] = 4
        self.write('capture.json', capture)
        requests, _ = self.verified()
        self.assertEqual(requests, {'first': (4, self.request)})
        self.events[3]['attemptContext']['plan'] = 'nested'
        self.write_journal()
        with self.assertRaisesRegex(compare.EvidenceError, 'tool-free reasoner'):
            self.verified()
        self.events[3]['attemptContext']['node'] = 'different'
        self.write_journal()
        with self.assertRaisesRegex(compare.EvidenceError, 'loaded plan frame'):
            self.verified()

    def test_routed_direct_journal_requires_a_reachable_authored_model_frame(self):
        task = {'model': 'coder', 'prompt': 'choose.md', 'tools': ['flow.choose'], 'completion': 'flow-route'}
        coder_models = {'coder': {'ctx': 2048}}
        reasoner_models = {'reasoner': {'ctx': 2048}}
        nodes = {'step': {'kind': 'task', 'taskRef': 'advise', 'routes': {'done': 'end'}},
                 'end': {'kind': 'end', 'outcome': 'succeeded'}}
        self.events[2]['slot'] = 'coder'
        call = self.events[2]

        def source(root, frame, depth, child=None):
            self.plan = compare.protocol.canonical(root)
            bundle = self.write_bundle(task=task, prompts={'choose.md': b'Choose.'},
                                       child=None if child is None else compare.protocol.canonical(child))
            event = dict(plan=root['id'], sha256=compare.sha(self.plan))
            self.events = [dict(event, type='run_started'), dict(event, type='plan_loaded')]
            if child is not None:
                child_sha = compare.sha(compare.protocol.canonical(child))
                self.events.append(dict(type='plan_loaded', plan=child['id'], sha256=child_sha))
            call['attemptContext'].update(plan=frame, frameDepth=depth)
            self.events.append(call)
            seq = len(self.events)
            self.write_journal()
            self.write('requests.json', {'format': compare.FORMAT, 'cases': [{'caseId': 'first', 'eventSeq': seq}]})
            capture = json.loads(self.capture.read_bytes())
            capture['calls'][0]['eventSeq'] = seq
            self.write('capture.json', capture)
            return compare.verified_source_requests(
                {'first': self.query}, self.selection, self.journal, self.capture, bundle,
                compare.sha(bundle.read_bytes()), lambda _case, *context: coder.coder_contract(*context),
                task_description='coder call',
            )[0]

        root = {'id': 'flow', 'nodes': nodes, 'models': coder_models}
        self.assertEqual(source(root, 'flow', 1), {'first': (3, self.request)})
        with self.assertRaisesRegex(compare.EvidenceError, 'outside the pinned plan tree or frame depth'):
            source(root, 'flow', 31)
        with self.assertRaisesRegex(compare.EvidenceError, 'no matching model slot'):
            source(root | {'models': reasoner_models}, 'flow', 1)
        child = root | {'id': 'child'}
        with self.assertRaisesRegex(compare.EvidenceError, 'outside the pinned plan tree or frame depth'):
            source(root, 'child', 2, child=child)
        with self.assertRaisesRegex(compare.EvidenceError, 'requires an authored foreach node'):
            invalid = root | {'nodes': nodes | {'step': nodes['step'] | {'body': {'flowRef': 'child'}}}}
            source(invalid, 'child', 2, child=child)
        parent = root | {'nodes': nodes | {'items': {'kind': 'foreach', 'body': {'flowRef': 'child'}}}}
        self.assertEqual(source(parent, 'child', 2, child=child), {'first': (4, self.request)})
        with self.assertRaisesRegex(compare.EvidenceError, 'invalid child plan reference'):
            source(parent, 'nested', 2, child=child | {'id': 'nested'})
        with self.assertRaisesRegex(compare.EvidenceError, 'no matching model slot'):
            source(parent, 'child', 2, child=child | {'models': reasoner_models})

    def test_routed_direct_source_checks_prompt_membership_and_authored_caps(self):
        task = {'model': 'coder', 'prompt': 'choose.md', 'tools': ['flow.choose'], 'completion': 'flow-route',
                'maxOutputTokens': 4, 'generationTimeoutS': 3}
        root = {'id': 'flow', 'models': {'coder': {'ctx': 2048}},
                'nodes': {'step': {'kind': 'task', 'taskRef': 'advise', 'routes': {'done': 'end'}},
                          'end': {'kind': 'end', 'outcome': 'succeeded'}}}
        self.plan = compare.protocol.canonical(root)
        for event in self.events[:2]:
            event['sha256'] = compare.sha(self.plan)
        self.events[2]['slot'] = 'coder'
        self.write_journal()
        original = self.journal.read_bytes(), self.capture.read_bytes()

        def source(change=None, registry='tasks.yaml'):
            bundle = self.write_bundle(task=task | (change or {}), registry=registry, prompts={'choose.md': b'Choose.'})
            self.assertEqual((self.journal.read_bytes(), self.capture.read_bytes()), original)
            return compare.verified_source_requests(
                {'first': self.query}, self.selection, self.journal, self.capture, bundle,
                compare.sha(bundle.read_bytes()), lambda _case, *context: coder.coder_contract(*context),
                task_description='coder call',
            )[0]

        # The application's remaining budgets can reduce the captured limits.
        # The original 3 tokens, 2 seconds + 13 ns, and stop list remain exact.
        expected = {'first': (3, self.request)}
        self.assertEqual(source(), expected)
        self.assertEqual(source({'prompt': '../choose.md'}, 'tasks/registry.yaml'), expected)
        for prompt in ('absent.md', '../choose.md', '/choose.md', 'missing/../choose.md', 'choose.md/'):
            with self.subTest(prompt=prompt), self.assertRaisesRegex(compare.EvidenceError, 'verified bundle manifest'):
                source({'prompt': prompt})
        with self.assertRaisesRegex(compare.EvidenceError, 'token bound exceeds'):
            source({'maxOutputTokens': 2})
        with self.assertRaisesRegex(compare.EvidenceError, 'timeout exceeds'):
            source({'generationTimeoutS': 2})

    def test_routed_journal_rejects_a_later_call_within_an_attempt(self):
        task = {'model': 'coder', 'prompt': 'choose.md', 'tools': ['flow.choose'], 'completion': 'flow-route',
                'loop': {'maxSteps': 5}}
        node = {'kind': 'task', 'taskRef': 'advise', 'routes': {'done': 'end'},
                'onError': {'retry': 1, 'then': 'end'}}
        call = self.events[2]
        call.update(slot='coder', failed=True, finishReason=None)
        call['attemptContext']['attempt'] = 2
        call['modelIo']['response'] = None
        self.events.insert(2, dict(call, attemptContext=call['attemptContext'] | {'attempt': 1}))
        self.events.insert(3, {'type': 'error', 'class': 'model-error', 'node': 'step', 'plan': 'flow'})
        self.write('requests.json', {'format': compare.FORMAT, 'cases': [{'caseId': 'first', 'eventSeq': 5}]})
        capture = json.loads(self.capture.read_bytes())
        capture['calls'][0].update(eventSeq=5, responseText=None)
        self.write('capture.json', capture)

        def selected(ordinal, bundle):
            call['modelCallOrdinal'] = ordinal
            self.write_journal()
            return compare.verified_source_requests(
                {'first': self.query}, self.selection, self.journal, self.capture, bundle,
                compare.sha(bundle.read_bytes()), lambda _case, *context: coder.coder_contract(*context),
                task_description='coder call',
            )[0]

        for completion in coder.ROUTED_MODES:
            mixed = completion == 'tool-or-route'
            step = node | {'onVerified': 'end'} if mixed else node
            plan = {'id': 'flow', 'models': {'coder': {'ctx': 2048}},
                    'nodes': {'step': step, 'end': {'kind': 'end', 'outcome': 'succeeded'}}}
            self.plan = compare.protocol.canonical(plan)
            for event in self.events[:2]:
                event['sha256'] = compare.sha(self.plan)
            authored = (task | {'completion': completion, 'tools': ['flow.choose', 'local.calculate'],
                                'loop': {'maxSteps': 1}}) if mixed else task
            archive = self.write_bundle(task=authored, prompts={'choose.md': b'Choose.'})
            with self.subTest(completion=completion):
                self.assertEqual(selected(1, archive), {'first': (5, self.request)})
                with self.assertRaisesRegex(compare.EvidenceError, 'first model call'):
                    selected(2, archive)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'probe uses Linux procfs descriptors')
    def test_exact_request_reaches_both_probes_and_failures_count(self):
        probe = self.root / 'scripted-probe'
        probe.write_text(f'#!{sys.executable}\n' + '''
import json, sys
task = json.load(sys.stdin)
assert task['request']['prompt'].endswith('B.\\n')
assert task['request']['grammarGbnf'] == 'root ::= "A" | "B"'
assert task['request']['maxTokens'] == 3
assert task['request']['maxDuration'] == {'secs': 2, 'nanos': 13}
assert task['request']['stop'] == ['?!', '!']
assert task['settings'] == {'contextTokens': 2048, 'seed': 42, 'temperature': 0.0, 'topP': 1.0}
assert set(task) == {'request', 'settings'}
with open(sys.argv[1], 'rb') as model:
    ok = model.read() == b'GGUF\x2dref'
print(json.dumps(dict(finish='stop' if ok else 'timeout', response='B' if ok else 'partial',
                      runtime='llama.cpp', metrics=dict(inputTokens=0))))
''')
        probe.chmod(0o700)
        options = self.options(probe)
        output = options.output
        result = compare.compare(options)
        self.assertEqual(result['finishCounts'], {'stop': 1, 'timeout': 1})
        pack, digest = compare.protocol.load_pack(self.pack)
        rows = compare.protocol.load_records(output / 'observations.jsonl', pack, digest)
        self.assertEqual(len(rows), 4)
        proof = json.loads((output / 'proof.json').read_bytes())
        self.assertEqual(proof['format'], 'trollm.host-replay.v1')
        self.assertFalse((output / 'derived-case-pack.json').exists())
        self.assertEqual(proof['observationsSha256'], compare.sha((output / 'observations.jsonl').read_bytes()))
        paired = proof['report']['semanticQuality']['paired']
        self.assertEqual((paired['trials'], paired['baselineCorrect'], paired['candidateCorrect']), (1, 1, 0))
        self.assertNotIn('partial', (output / 'observations.jsonl').read_text())
        partial = json.loads((output / 'partial-replies.jsonl').read_bytes())
        self.assertEqual((partial['finish'], partial['response']), ('timeout', 'partial'))
        with self.assertRaises(FileExistsError):
            compare.write_results(output, [], {}, [])
        self.assertEqual(list(self.root.glob('.trollm-replay-*')), [])
        self.assertNotIn('original-separate', (output / 'proof.json').read_text())
        self.assertEqual(proof['trials'][0]['requestSha256'], proof['trials'][1]['requestSha256'])
        self.assertTrue(all(trial['eventSeq'] == 3 and 'sourceEventSeq' not in trial for trial in proof['trials']))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'probe uses Linux procfs descriptors')
    def test_derived_case_and_evidence_keep_the_verified_original_separate(self):
        suffix = '\r\n  Answer exactly ✓\n'
        derived_query = self.query + suffix
        probe = self.root / 'scripted-probe'
        probe.write_text(f'#!{sys.executable}\n')
        probe.chmod(0o700)
        options = self.options(probe, **self.suffix_options(suffix.encode()))
        originals = {path: path.read_bytes() for path in (self.capture, self.journal, self.pack)}
        received = []

        def invoke(_probe, model, request, _settings, _watchdog):
            with open(f'/proc/self/fd/{model}', 'rb') as stream:
                response = 'B' if stream.read() == b'GGUF-ref' else 'A'
            received.append((request, response))
            return dict(finish='stop', runtime='llama.cpp', response=response, metrics={'inputTokens': 0})

        with patch.object(compare, 'invoke', side_effect=invoke):
            result = compare.compare(options)
        self.assertEqual(result, {'trials': 2, 'finishCounts': {'stop': 2}})
        expected = dict(self.request, prompt=derived_query)
        self.assertEqual(received, [(expected, 'B'), (expected, 'A')])
        self.assertEqual({path: path.read_bytes() for path in originals}, originals)

        output = options.output
        path = output / 'derived-case-pack.json'
        self.assertEqual(output.stat().st_mode & 0o777, 0o700)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        original_pack, original_sha = compare.protocol.load_pack(self.pack)
        pack, pack_sha = compare.protocol.load_pack(path)
        self.assertNotEqual(pack_sha, original_sha)
        self.assertEqual(pack_sha, compare.sha(path.read_bytes()))
        self.assertEqual(pack, dict(original_pack, cases=[dict(original_pack['cases'][0], query=derived_query)]))
        proof = json.loads((output / 'proof.json').read_bytes())
        self.assertEqual(proof['format'], 'trollm.host-prompt-variant.v1')
        source = proof['source']
        self.assertEqual(source['kind'], 'derived-prompt-suffix')
        self.assertEqual(source['original'], self.verified()[1])
        self.assertEqual(source['originalCasePackSha256'], original_sha)
        self.assertEqual(source['derivedCasePackSha256'], pack_sha)
        self.assertEqual(source['suffixSha256'], options.prompt_suffix_sha256)
        self.assertEqual(source['suffixUtf8Bytes'], len(suffix.encode()))
        original_request_sha = compare.sha(compare.protocol.canonical(self.request))
        derived_request_sha = compare.sha(compare.protocol.canonical(expected))
        self.assertEqual(source['cases']['first'], dict(eventSeq=3, originalRequestSha256=original_request_sha,
                                                        derivedRequestSha256=derived_request_sha))
        self.assertEqual({trial['requestSha256'] for trial in proof['trials']}, {derived_request_sha})
        self.assertTrue(all(trial['sourceEventSeq'] == 3 and 'eventSeq' not in trial for trial in proof['trials']))

        evidence_path = output / 'observations.jsonl'
        records = compare.protocol.load_records(evidence_path, pack, pack_sha)
        for row in records:
            self.assertEqual(row['trial']['casePackSha256'], pack_sha)
            self.assertNotIn('flowSha256', row['trial'])
            self.assertNotIn('event', row)
            self.assertIn('appended suffix', row['source']['name'])
            self.assertEqual(row['source']['sha256'], compare.sha(compare.protocol.canonical(source)))
        with self.assertRaises(compare.EvidenceError):
            compare.protocol.load_records(evidence_path, original_pack, original_sha)
        with self.assertRaisesRegex(compare.EvidenceError, 'Replay proof or candidate selection differs'):
            compare_fitness.host_block(output, pack, pack_sha, ['base', 'alternate'])

        projected = providers.project('foundry', pack, pack_sha, records)
        self.assertEqual(projected['case_pack_sha256'], pack_sha)
        items = [row['item'] for row in projected['create_run']['data_source']['source']['content']]
        self.assertEqual(
            [(item['candidate'], item['query'], item['ground_truth'], item['response']) for item in items],
            [('alternate', derived_query, 'B', 'A'), ('base', derived_query, 'B', 'B')],
        )
        self.assertTrue(all(item['case_id'] == 'first' and item['case_pack_sha256'] == pack_sha for item in items))

    @unittest.skipUnless(sys.platform.startswith('linux'), 'probe uses Linux procfs descriptors')
    def test_derived_trial_ids_bind_distinct_verified_bundles(self):
        probe = self.root / 'scripted-probe'
        probe.write_text(f'#!{sys.executable}\n')
        probe.chmod(0o700)
        suffix = self.suffix_options(b'\nAnswer with one label.')
        def invoke(*_):
            return dict(finish='stop', runtime='llama.cpp', response='B', metrics={'inputTokens': 0})

        first = self.options(probe, **suffix)
        with patch.object(compare, 'invoke', side_effect=invoke):
            compare.compare(first)
            # Add a separate pinned plan without changing the journaled entry plan.
            child = json.dumps(dict(id='nested', nodes={'step': dict(kind='task', taskRef='advise')})).encode()
            self.write_bundle(child=child)
            second = self.options(probe, output=self.root / 'second', **suffix)
            self.assertNotEqual(first.flow_sha256, second.flow_sha256)
            compare.compare(second)
            later = self.options(probe, output=self.root / 'later', repeat=2, **suffix)
            compare.compare(later)

        pack, digest = compare.protocol.load_pack(first.output / 'derived-case-pack.json')
        self.assertEqual(compare.protocol.load_pack(second.output / 'derived-case-pack.json'), (pack, digest))
        self.assertEqual(compare.protocol.load_pack(later.output / 'derived-case-pack.json'), (pack, digest))
        first_path, second_path, later_path = [
            options.output / 'observations.jsonl' for options in (first, second, later)
        ]
        a = compare.protocol.load_records(first_path, pack, digest)
        b = compare.protocol.load_records(second_path, pack, digest)
        self.assertNotEqual(a[0]['source']['sha256'], b[0]['source']['sha256'])
        self.assertTrue({row['trial']['id'] for row in a}.isdisjoint(row['trial']['id'] for row in b))
        with self.assertRaisesRegex(compare.EvidenceError, 'Ambiguous case, candidate and repeat'):
            compare.protocol.load_records([first_path, second_path], pack, digest)
        combined = compare.protocol.load_records([first_path, later_path], pack, digest)
        coverage = compare.protocol.report(pack, combined)['semanticQuality']['candidates']
        self.assertEqual({name: row['attempted'] for name, row in coverage.items()}, {'alternate': 2, 'base': 2})

    @unittest.skipUnless(sys.platform.startswith('linux'), 'probe uses Linux procfs descriptors')
    def test_invalid_suffix_modes_fail_before_loading_models(self):
        cases = [
            (b'text', {'prompt_suffix_sha256': None}, 'both a prompt suffix file'),
            (b'text', {'prompt_suffix': None}, 'both a prompt suffix file'),
            (b'text', {'prompt_suffix_sha256': '0' * 64}, 'incorrect SHA-256'),
            (b'', {}, 'Empty prompt suffix'),
            (b'\xff', {}, 'valid UTF-8'),
            (b'a' * (compare.MAX_INPUT + 1), {}, 'bounded regular file'),
            ('é'.encode() * 32768, {}, 'Invalid case text'),
        ]
        with patch.object(compare, 'candidate_files') as candidate_files:
            for raw, overrides, message in cases:
                with self.subTest(message=message):
                    options = self.options(**self.suffix_options(raw, **overrides))
                    with self.assertRaisesRegex(compare.EvidenceError, message):
                        compare.compare(options)
                    self.assertFalse(options.output.exists())
            candidate_files.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith('linux'), 'probe uses Linux procfs descriptors')
    def test_variant_verifies_original_before_derivation(self):
        options = self.options(**self.suffix_options(b' appended'))
        pack, _ = compare.protocol.load_pack(self.pack)
        pack['cases'][0]['query'] += ' appended'
        self.write('cases.json', pack)
        with patch.object(compare, 'derive_prompt_variant') as derive:
            with self.assertRaisesRegex(compare.EvidenceError, 'differs from the labelled'):
                compare.compare(options)
            derive.assert_not_called()
        self.write('cases.json', dict(pack, cases=[dict(pack['cases'][0], query=self.query)]))
        capture = json.loads(self.capture.read_bytes())
        capture['calls'][0]['request']['maxTokens'] = 2
        self.write('capture.json', capture)
        with patch.object(compare, 'derive_prompt_variant') as derive:
            with self.assertRaises(compare.EvidenceError):
                compare.compare(options)
            derive.assert_not_called()
        self.assertFalse(options.output.exists())

    @unittest.skipUnless(sys.platform.startswith('linux'), 'probe uses Linux procfs descriptors')
    def test_variant_checks_serialized_request_and_pack_limits(self):
        options = self.options(**self.suffix_options(b'X' * 1024))
        with patch.object(compare, 'candidate_files') as candidate_files:
            with patch.object(compare, 'MAX_INPUT', 1024):
                with self.assertRaisesRegex(compare.EvidenceError, 'request exceeds the probe input limit'):
                    compare.compare(options)
            with patch.object(compare.protocol, 'MAX_PACK', 1024):
                with self.assertRaisesRegex(compare.EvidenceError, 'case pack exceeds its byte limit'):
                    compare.compare(options)
            candidate_files.assert_not_called()
        self.assertFalse(options.output.exists())

    def test_derived_pack_publication_does_not_require_hardlinks(self):
        output = self.root / 'destination'
        original_umask = compare.os.umask(0)
        try:
            with patch.object(compare.os, 'link', side_effect=OSError('hardlinks unavailable')) as link:
                compare.write_results(output, [], {}, [], derived_pack=b'{}')
                link.assert_not_called()
        finally:
            compare.os.umask(original_umask)
        self.assertEqual(output.stat().st_mode & 0o777, 0o700)
        pack = output / 'derived-case-pack.json'
        self.assertEqual(pack.stat().st_mode & 0o777, 0o600)
        self.assertEqual(pack.read_bytes(), b'{}')
        self.assertEqual(list(self.root.glob('.trollm-replay-*')), [])

    def test_derived_pack_write_failure_leaves_no_visible_batch(self):
        output = self.root / 'destination'
        with patch.object(compare.os, 'fchmod', side_effect=OSError('mode change failed')):
            with self.assertRaisesRegex(OSError, 'mode change failed'):
                compare.write_results(output, [], {}, [], derived_pack=b'{}')
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob('.trollm-replay-*')), [])

    def test_failed_rename_releases_its_empty_reservation(self):
        staged = self.root / 'complete'
        staged.mkdir()
        output = self.root / 'destination'
        with patch.object(compare.os, 'rename', side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError):
                compare.rename_no_replace(staged, output)
        self.assertFalse(output.exists())
        self.assertTrue(staged.is_dir())

    def test_concurrent_writers_publish_one_complete_batch(self):
        output = self.root / 'shared'
        def attempt(owner):
            try:
                compare.write_results(output, [{'id': owner}], {'owner': owner}, [])
            except FileExistsError:
                return False
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt, ['first', 'second'])), 1)
        owner = json.loads((output / 'proof.json').read_bytes())['owner']
        self.assertEqual(json.loads((output / 'observations.jsonl').read_bytes()), {'id': owner})


if __name__ == '__main__':
    unittest.main()
