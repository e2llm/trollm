from collections import Counter
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import run_evidence as evidence


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.secret = 'synthetic ☃ input'
        self.req = dict(prompt=self.secret, grammarGbnf='root ::= "yes"', maxTokens=4,
                        maxDuration={'secs': 1, 'nanos': 99}, stop=['END', 'STOP'])
        self.text = 'yes'
        self.receipt = dict(format='trollm.model-io.v1', maxTokens=4, maxDuration={'secs': 1, 'nanos': 99},
                            stopSha256=[evidence.digest(x) for x in ['END', 'STOP']],
                            response={'utf8Bytes': 3, 'sha256': evidence.digest(self.text)}, firstSampledTokenMs=0)
        self.event = dict(seq=3, ts=5, runId='example-1', type='model_call', taskRef='summary', failed=False,
                          attemptContext={'epoch': 'sample', 'attempt': 1}, modelCallOrdinal=1,
                          requestPromptUtf8Bytes=len(self.secret.encode()), requestPromptSha256=evidence.digest(self.secret),
                          grammarSha256=evidence.digest(self.req['grammarGbnf']), modelIo=self.receipt)
        self.record = dict(eventSeq=3, request=self.req, responseText=self.text)
        self.case = dict(format='trollm.model-call-capture.v1', runId='example-1', omittedCalls=0, calls=[self.record])
        self.first = dict(seq=1, ts=0, type='run_started', runId='example-1')

    def analyze(self, events=None, supplied=None):
        rows = [self.first, self.event] if events is None else events
        journal = io.BytesIO(b'\n'.join(json.dumps(v).encode() for v in rows) + b'\n')
        if supplied is None:
            supplied = self.case
        path = self.root / 'cases.json'
        path.write_text(json.dumps(supplied))
        return evidence.coverage(journal, evidence.read_capture(path))

    def test_matching_values_and_sparse_main_sequence(self):
        result = self.analyze()
        self.assertEqual((result['verifiedRequests'], result['verifiedResponses'], result['sequenceDiscontinuities']), (1, 1, 1))
        self.assertEqual(result['withResponseHash'], 1)
        self.assertNotIn(self.secret, json.dumps(result, ensure_ascii=False))
        for key in ('runId', 'prompt', 'responseText', 'requestPromptSha256'):
            self.assertNotIn(key, result)

    def test_local_content_matches_bytes_without_claiming_a_captured_request(self):
        grammar = self.req['grammarGbnf']
        blobs = []
        for i, value in enumerate((self.secret, grammar, self.text, self.secret)):
            path = self.root / str(i)
            path.write_bytes(value.encode())
            blobs.append(path)
        data = b'\n'.join(json.dumps(row).encode() for row in [self.first, self.event])
        result = evidence.coverage(io.BytesIO(data), content=evidence.read_content(blobs), list_matches=True)
        self.assertEqual(result['matchedContent'], dict(
            distinctSuppliedTexts=3, promptTextMatches=1, grammarTextMatches=1, responseTextMatches=1,
            promptAndGrammarMatches=1, distinctPromptAndGrammarPairs=1, reconstructableRequests=0,
            promptAndGrammarEventSeqs=[3], reconstructableRequestEventSeqs=[]))
        self.assertEqual((result['verifiedRequests'], result['verifiedResponses']), (0, 0))
        self.assertNotIn('matchedContent', evidence.coverage(io.BytesIO(data)))
        self.assertNotIn(self.secret, json.dumps(result, ensure_ascii=False))
        self.assertNotIn(evidence.digest(self.text), json.dumps(result))
        cli = subprocess.run([sys.executable, evidence.__file__, '-', '--list-matches',
                              '--content', *blobs[:2], '--content', *blobs[2:]],
                             input=data, capture_output=True, timeout=4, check=True)
        self.assertEqual(json.loads(cli.stdout), result)
        for stop in self.req['stop']:
            path = self.root / stop
            path.write_bytes(stop.encode())
            blobs.append(path)
        matched = evidence.coverage(io.BytesIO(data), content=evidence.read_content(blobs),
                                    list_matches=True)['matchedContent']
        self.assertEqual(matched['reconstructableRequests'], 1)
        self.assertEqual(matched['reconstructableRequestEventSeqs'], [3])

    def test_legacy_known_absent_grammar_missing_grammar_and_direct_step(self):
        legacy = {k: v for k, v in self.event.items() if k not in ('modelIo', 'grammarSha256')}
        empty = self.root / 'empty'
        empty.write_bytes(b'')
        prompt = self.root / 'prompt'
        prompt.write_text(self.secret, encoding='utf-8')
        rows = [self.first, legacy, legacy | {'seq': 4, 'grammarSha256': None},
                legacy | {'seq': 5, 'grammarSha256': None},
                legacy | {'seq': 6, 'grammarSha256': evidence.digest('')},
                legacy | {'seq': 7, 'grammarSha256': evidence.digest('another grammar')},
                legacy | {'seq': 8, 'type': 'direct_tool_step', 'grammarSha256': None}]
        result = evidence.coverage(io.BytesIO(b'\n'.join(json.dumps(x).encode() for x in rows)),
                                   content=evidence.read_content([empty, prompt]), list_matches=True)
        self.assertEqual(result['matchedContent'], dict(
            distinctSuppliedTexts=2, promptTextMatches=5, grammarTextMatches=1, responseTextMatches=0,
            promptAndGrammarMatches=3, distinctPromptAndGrammarPairs=2, reconstructableRequests=0,
            promptAndGrammarEventSeqs=[4, 5, 6], reconstructableRequestEventSeqs=[]))
        self.assertEqual(result['recordedDirectToolSteps'], 1)

    def test_content_requires_exact_bytes_and_consistent_recorded_lengths(self):
        prompt = self.root / 'prompt'
        with prompt.open('wb') as output:
            output.write(self.secret.encode() + b'\r\n')
        def data():
            return io.BytesIO(b'\n'.join(json.dumps(x).encode() for x in (self.first, self.event)))

        self.assertEqual(evidence.coverage(data(), content=evidence.read_content([prompt]))
                         ['matchedContent']['promptTextMatches'], 0)
        prompt.write_bytes(self.secret.encode())
        self.event['requestPromptUtf8Bytes'] += 1
        with self.assertRaisesRegex(evidence.EvidenceError, 'Prompt size'):
            evidence.coverage(data(), content=evidence.read_content([prompt]))
        prompt.write_bytes(self.text.encode())
        self.receipt['response']['utf8Bytes'] += 1
        with self.assertRaisesRegex(evidence.EvidenceError, 'Response size'):
            evidence.coverage(data(), content=evidence.read_content([prompt]))

    def test_content_files_are_bounded_utf8_and_fail_privately(self):
        from unittest.mock import patch
        path = self.root / 'private-filename'
        path.write_bytes(b'x')
        with patch.object(evidence, 'MAX_CAPTURE_TEXT', 1), self.assertRaises(evidence.EvidenceError):
            evidence.read_content([path, path])
        with patch.object(evidence, 'MAX_CASES', 1), self.assertRaises(evidence.EvidenceError):
            evidence.read_content([path, path])
        path.write_bytes(self.secret.encode() + b'\xff')
        result = subprocess.run([sys.executable, evidence.__file__, '-', '--content', path],
                                input=b'', capture_output=True, timeout=4)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'')
        for private in (self.secret.encode(), path.name.encode()):
            self.assertNotIn(private, result.stderr)

    def test_legacy_input_match_does_not_verify_request_contract_or_output(self):
        self.event.pop('modelIo')
        self.record['responseText'] = 'unverified legacy candidate'
        result = self.analyze()
        self.assertEqual((result['legacyPromptMatches'], result['verifiedRequests'], result['verifiedResponses']), (1, 0, 0))
        self.event.pop('requestPromptSha256')
        self.assertEqual(self.analyze()['legacyPromptMatches'], 0)

    def test_direct_step_is_never_model_coverage(self):
        direct = dict(seq=2, ts=4, type='direct_tool_step', runId='example-1')
        result = self.analyze([self.first, direct, self.event])
        self.assertEqual((result['modelCallRecords'], result['recordedDirectToolSteps']), (1, 1))
        self.record['eventSeq'] = 2
        with self.assertRaises(evidence.EvidenceError):
            self.analyze([self.first, direct, self.event])

    def test_legacy_response_status_preserves_known_failures_and_unknowns(self):
        self.event.pop('modelIo')
        for failed, response in [(False, None), (True, '')]:
            self.event['failed'] = failed
            self.record['responseText'] = response
            with self.subTest(failed=failed), self.assertRaises(evidence.EvidenceError):
                self.analyze()
        self.record.pop('responseText')
        self.assertEqual(self.analyze()['legacyPromptMatches'], 1)
        self.event.pop('failed')
        self.record['responseText'] = 'unknown original'
        self.assertEqual(self.analyze()['verifiedResponses'], 0)

    def test_v1_requires_explicit_timing_and_task_reference(self):
        for obj, field in [(self.receipt, 'firstSampledTokenMs'), (self.event, 'taskRef')]:
            value = obj.pop(field)
            with self.subTest(field=field), self.assertRaises(evidence.EvidenceError):
                self.analyze()
            obj[field] = value
        # Older native registries can admit an empty task key. Correlation
        # uses the committed event sequence and does not depend on this label.
        self.event['taskRef'] = ''
        self.assertEqual(self.analyze()['verifiedResponses'], 1)

    def test_missing_response_is_distinct_from_empty_response(self):
        self.record.pop('responseText')
        result = self.analyze()
        self.assertEqual((result['verifiedRequests'], result['withResponseHash'], result['verifiedResponses']), (1, 1, 0))
        self.event['failed'] = True
        self.receipt['response'] = None
        self.record['responseText'] = None
        result = self.analyze()
        self.assertEqual((result['verifiedRequests'], result['withResponseHash'], result['verifiedResponses']), (1, 0, 0))
        self.record['responseText'] = ''
        with self.assertRaises(evidence.EvidenceError):
            self.analyze()

    def test_substitutions_cannot_pass(self):
        for field, value in [('prompt', 'other'), ('grammarGbnf', None), ('stop', ['STOP','END']),
                             ('maxTokens', 3), ('maxDuration', {'secs': 1, 'nanos': 100})]:
            with self.subTest(field=field):
                case = copy.deepcopy(self.case)
                case['calls'][0]['request'][field] = value
                with self.assertRaises(evidence.EvidenceError):
                    self.analyze(supplied=case)
        self.record['responseText'] = 'wrong'
        with self.assertRaises(evidence.EvidenceError):
            self.analyze()

    def test_mixed_and_ambiguous_records_fail(self):
        repeated = self.event | {'seq': 4}
        self.assertEqual(self.analyze([self.first, self.event, repeated])['duplicateModelIdentityRecords'], 1)
        for case in [self.case | {'runId':'other'}, self.case | {'calls':[self.record,self.record]},
                     self.case | {'calls':[self.record | {'eventSeq':10}]}]:
            with self.subTest(case=case), self.assertRaises(evidence.EvidenceError):
                self.analyze(supplied=case)
        with self.assertRaises(evidence.EvidenceError):
            self.analyze([self.first, self.event, self.event])
        restarted = self.first | {'seq': 2}
        self.assertEqual(self.analyze([self.first, restarted, self.event])['runStartRecords'], 2)
        with self.assertRaises(evidence.EvidenceError):
            self.analyze([self.first, restarted | {'runId': 'other'}, self.event])
        for wrong_stream in ('live_call', '', 'unknown'):
            with self.subTest(wrong_stream=wrong_stream), self.assertRaises(evidence.EvidenceError):
                self.analyze([self.first, self.first | {'seq': 2, 'type': wrong_stream}, self.event])
        with self.assertRaises(evidence.EvidenceError):
            evidence.document(b'{"seq":1,"seq":2}')

    def test_cli_diagnostics_do_not_echo_private_fields(self):
        path = self.root / 'case.json'
        path.write_text(json.dumps(self.case))
        self.event['requestPromptSha256'] = evidence.digest('wrong')
        content = '\n'.join(json.dumps(v, ensure_ascii=False) for v in [self.first,self.event])
        result = subprocess.run([sys.executable, str(Path(evidence.__file__)), '-', '--capture', str(path)],
                                input=content, text=True, capture_output=True, timeout=4)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertNotIn(self.secret, result.stderr)
        self.assertNotIn(self.event['requestPromptSha256'], result.stderr)

    def test_public_v342_journals_report_the_observed_coverage(self):
        root = Path(__file__).resolve().parents[1]
        fixture = root / 'crates/trollm-core/tests/fixtures/v342_static_inputs.json'
        pairs = json.loads(fixture.read_text(encoding='utf-8'))
        # Cargo tests pin the producer's actual bytes against these digests and lengths.
        sizes = {}
        expected = {}
        for row in pairs:
            prompt, grammar = row['prompt'], row['grammar']
            for text in (prompt, grammar):
                if text is not None:
                    self.assertEqual(sizes.setdefault(text['sha256'], text['utf8Bytes']), text['utf8Bytes'])
            key = (prompt['sha256'], grammar['sha256'] if grammar is not None else None)
            self.assertNotIn(key, expected)
            expected[key] = row['occurrences']
        self.assertEqual(len(expected), 18)
        self.assertEqual(len(sizes), 33)

        examples = root / 'examples/run-342'
        for device, count, paired in [('a04e', 578, 511), ('s21', 562, 495)]:
            with self.subTest(device=device), zipfile.ZipFile(examples / device / 'run-evidence.zip') as archive:
                main, = [name for name in archive.namelist() if name.endswith('/events.jsonl')]
                journal = archive.read(main)
                result = evidence.coverage(io.BytesIO(journal), content=sizes, list_matches=True)
                self.assertEqual(result['modelCallRecords'], count)
                self.assertEqual(result['withPromptHash'], count)
                self.assertEqual(result['withRequestContract'], 0)
                self.assertEqual(result['withResponseHash'], 0)
                self.assertEqual((result['verifiedRequests'], result['verifiedResponses']), (0, 0))
                matches = result['matchedContent']
                self.assertEqual(matches['promptTextMatches'], paired)
                self.assertEqual(matches['promptAndGrammarMatches'], paired)
                self.assertEqual(matches['distinctPromptAndGrammarPairs'], 18)
                self.assertEqual(matches['reconstructableRequests'], 0)
                self.assertEqual(matches['responseTextMatches'], 0)

                seqs = set(matches['promptAndGrammarEventSeqs'])
                events = (json.loads(line) for line in journal.splitlines() if line.strip())
                observed = Counter((event['requestPromptSha256'], event['grammarSha256'])
                                   for event in events if event['seq'] in seqs)
                self.assertEqual(observed, Counter({pair: counts[device] for pair, counts in expected.items()}))


class HostControlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / 'crates/trollm-models/examples/v342/replay.py'
        spec = importlib.util.spec_from_file_location('v342_host_control', source)
        cls.control = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.control)

    def test_native_control_reports_only_numeric_measurements_and_known_finishes(self):
        parse = self.control.measured_fields
        row = b'MEASURE\tstop\t1\t45\t29\t978\t23472\t106\t10436\t12563\t10624\n'
        result = parse(row)
        self.assertEqual((result['finish'], result['matchesGrant'], result['tokensIn']), ('stop', True, 45))
        self.assertEqual(result['firstSampledTokenMs'], 10624)
        partial = parse(b'MEASURE\tlength\t0\t5\t2\t0\t8\t\t\t\t\n')
        self.assertFalse(partial['matchesGrant'])
        self.assertIsNone(partial['firstSampledTokenMs'])
        self.assertEqual(parse(b'MEASURE\tgeneration_error\t1\t9\n'),
                         {'finish': 'generation_error', 'loadMs': 1, 'durationMs': 9})
        self.assertEqual(parse(row + row), {'finish': 'invalid_probe_output'})
        self.assertEqual(parse(b'MEASURE\tstop\tprivate output\n'), {'finish': 'invalid_probe_output'})

    def test_native_control_stages_only_the_pinned_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / 'content', Path(tmp) / 'staging'
            source.mkdir()
            target.mkdir()
            name = evidence.digest('public fixture')
            reference = {'sha256': name, 'utf8Bytes': len('public fixture')}
            (source / name).write_bytes(b'another sample')
            with self.assertRaises(evidence.EvidenceError):
                self.control.stage_content(source, target, reference)
            self.assertEqual(list(target.iterdir()), [])
            (source / name).write_bytes(b'public fixture')
            self.assertEqual(self.control.stage_content(source, target, reference).read_bytes(), b'public fixture')
            with self.assertRaises(evidence.EvidenceError):
                self.control.stage_content(source, target, {**reference, 'utf8Bytes': 0})

    def test_cohort_requires_the_original_joint_pairs_and_each_frequency(self):
        digests = [evidence.digest(text) for text in ('a', 'b', 'first', 'second')]
        a, b, first, second = digests
        sizes = dict(zip(digests, (1, 1, 5, 6)))
        events = [dict(seq=1, ts=0, type='run_started', runId='sample')]
        for seq, (prompt, grammar) in enumerate(((a, first), (a, first), (b, second)), 2):
            events.append(dict(seq=seq, ts=seq, type='model_call', runId='sample',
                               requestPromptSha256=prompt, requestPromptUtf8Bytes=1, grammarSha256=grammar))
        data = b'\n'.join(json.dumps(e).encode() for e in events)
        self.control.verify_cohort(io.BytesIO(data), sizes, {(a, first): 2, (b, second): 1})
        for wrong in ({(a, second): 2, (b, first): 1}, {(a, first): 1, (b, second): 2}):
            with self.assertRaises(evidence.EvidenceError):
                self.control.verify_cohort(io.BytesIO(data), sizes, wrong)

    @unittest.skipUnless(os.name == 'posix', 'native host control uses POSIX pipe polling')
    def test_native_control_bounds_noisy_output_and_times_out_idle_processes(self):
        import time
        output = self.control.probe_output([sys.executable, '-c', "print('x' * 262144)"],
                                           time.monotonic() + 5, ())
        self.assertEqual(output, {'finish': 'invalid_probe_output'})
        timeout = self.control.probe_output([sys.executable, '-c', 'import time; time.sleep(10)'],
                                            time.monotonic() + 0.1, ())
        self.assertEqual(timeout, {'finish': 'watchdog_timeout'})

    def test_native_control_counts_launch_failures(self):
        from unittest.mock import patch
        with patch.object(self.control.subprocess, 'Popen', side_effect=OSError('sensitive path')):
            result = self.control.run_case(Path('probe'), Path('model'), Path('a'), Path('b'), ('s', 't'))
        self.assertEqual(result['finish'], 'launch_error')
        self.assertNotIn('sensitive', json.dumps(result))

    @unittest.skipUnless(os.name == 'posix', 'native host control checks a retained POSIX file handle')
    def test_native_control_detects_replaced_or_modified_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'model'
            path.write_bytes(b'original')
            with evidence.local_file(path, 8) as weights:
                ident = self.control.file_identity(path.stat())
                self.control.verify_model_identity(weights, path, ident)
                other = path.with_name('replacement')
                other.write_bytes(b'modified')
                other.replace(path)
                with self.assertRaises(evidence.EvidenceError):
                    self.control.verify_model_identity(weights, path, ident)
            with evidence.local_file(path, 8) as weights:
                ident = self.control.file_identity(path.stat())
                path.write_bytes(b'x')
                with self.assertRaises(evidence.EvidenceError):
                    self.control.verify_model_identity(weights, path, ident)


if __name__ == '__main__':
    unittest.main()
