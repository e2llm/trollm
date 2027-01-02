"""Portable checks. The Rust example and smoke.py cover real executor integration."""

from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import yaml
from jsonschema import Draft202012Validator

from cases import datasets as data, runner, scorer, smoke
from protocol import ROOT, EvidenceError, canonical
from flow_checks import validate_fixed_tool_arguments, validate_task_execution, validate_task_node

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE / 'examples'
PIN = 'a' * 64


class Local(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)

    def file(self, *rows):
        path = self.temp / 'input.jsonl'
        path.write_bytes(b''.join((canonical(r) if isinstance(r, dict) else r) + b'\n' for r in rows))
        return path

    def test_retain_both_verified_examples_together_without_replacing_existing_reports(self):
        target = self.temp / 'results'
        args = ['smoke.py', '--packer', 'test', '--engine', 'test', '--reports', str(target)]
        examples = [({'passed': 10}, b'{"source":"lookup"}\n'), ({'failed': 4}, b'{"source":"queue"}\n')]
        with patch.object(sys, 'argv', args), patch.object(sys, 'stdout', new_callable=StringIO) as out:
            with patch.object(smoke, 'pack_and_check', side_effect=[examples[0], SystemExit('second failed')]):
                with self.assertRaisesRegex(SystemExit, 'second failed'):
                    smoke.main()
            self.assertFalse(target.exists())
            with patch.object(smoke, 'pack_and_check', side_effect=examples):
                smoke.main()
            self.assertEqual(json.loads(out.getvalue()), {'lookup': {'passed': 10}, 'queue': {'failed': 4}})
            with patch.object(smoke, 'pack_and_check', side_effect=examples[::-1]), patch.object(sys, 'stderr', StringIO()):
                with self.assertRaises(SystemExit) as failure:
                    smoke.main()
            self.assertEqual(failure.exception.code, 2)
        self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()},
                         {'lookup.json': examples[0][1], 'queue.json': examples[1][1]})

    def cli(self, *args, status=0):
        outcome = subprocess.run([sys.executable, '-B', HERE / 'runner.py', *args], capture_output=True,
                                 cwd=self.temp, timeout=20, check=False)
        self.assertEqual(outcome.returncode, status, outcome.stderr)
        return outcome

    def test_single_camp_row_can_be_checked_without_a_manual_id(self):
        path = EXAMPLES / 'camp.jsonl'
        cases, _ = data.dataset(path)
        self.assertEqual(data.export(cases, 'camp'), [json.loads(path.read_bytes())])
        recorded = self.file(dict(input=cases[0].text, response=cases[0].target))
        result = json.loads(self.cli('score', path, '--observations', recorded).stdout)
        self.assertEqual(result['summary']['passed'], 1)
        self.assertTrue(result['trials'][0]['id'].startswith('camp-'))
        with self.assertRaises(EvidenceError):
            data.dataset(self.file(json.loads(path.read_text()), json.loads(path.read_text())))

    def test_mlflow_round_trip_preserves_two_rows_with_identical_input(self):
        cases, _ = data.dataset(EXAMPLES / 'receipts.jsonl')
        exported = data.export(cases, 'mlflow')
        self.assertEqual(len({r['inputs']['case_id'] for r in exported}), 2)
        self.assertEqual(len({r['inputs']['text'] for r in exported}), 1)
        restored = data.dataset(self.file(*exported))[0]
        self.assertEqual(restored, cases)
        self.assertEqual(data.export(restored, 'inspect'),
                         [json.loads(line) for line in (EXAMPLES / 'receipts.jsonl').read_text().splitlines()])
        for broken in (exported[:1], [exported[0]] * 2):
            with self.assertRaises(EvidenceError):
                data.dataset(self.file(*broken))

    def test_fields_project_only_supplied_values_and_no_expectations(self):
        record = dict(inputs={'case_id': 'secret-test-key', 'value': 7, 'label': 'answer me'},
                      expectations={'expected_response': 'private-rubric'},
                      outputs={'response': 'private-observation'})
        path = self.file(record)
        with self.assertRaises(EvidenceError):
            data.dataset(path)
        cases, _ = data.dataset(path, inputs=data.mapping('{"value":"id","label":"query"}'))
        self.assertEqual(json.loads(cases[0].projection), {'id': 7, 'query': 'answer me'})
        self.assertEqual(data.recorded(None, cases)[0]['secret-test-key']['response'], 'private-observation')
        for fields in ('{"case_id":"value"}', '{"value":"id","label":"id"}'):
            with self.assertRaises(EvidenceError):
                data.mapping(fields)
        with self.assertRaises(EvidenceError):
            data.export(cases, 'inspect')
        renamed = self.file({'name': 'a', 'question': 'text', 'correct': 'supported'})
        cases, _ = data.dataset(renamed, columns=data.mapping('{"id":"name","input":"question","target":"correct"}'))
        self.assertEqual(cases[0].text, 'text')

    def test_invalid_rows_and_mismatched_observations_fail_closed(self):
        row = dict(id='row1', input='question', target='private-rubric')
        for bad in (row | {'target': ''}, row | {'input': ['chat']}, row | {'target': None},
                    row | {'metadata': {'rubric': 'custom'}}, row | {'metadata': {'id': 'other'}},
                    row | {'metadata': {'variant': 'baseline'}}, row | {'id': 'bad\n'},
                    {'id': 'x', 'input': 'missing target'}, row | {'outputs': {'response': 'answer'}},
                    b'{"id":"x","id":"y","input":"z","target":"q"}', b'{"x":1e400}', b'\xff',
                    b'{"x":' + b'['*25 + b']'*25 + b'}'):
            with self.subTest(value=bad), self.assertRaises((ValueError, EvidenceError)):
                data.dataset(self.file(bad))
        cases, _ = data.dataset(self.file(row))
        valid = dict(id='row1', input='question', response='reply')
        for broken in ([valid, valid], [valid | {'input': 'changed'}], [valid | {'id': 'missing'}],
                       [valid | {'status': 'timeout'}], [valid | {'response': True}]):
            with self.assertRaises(EvidenceError):
                data.recorded(self.file(*broken), cases)

    def test_existing_labelled_and_coder_decisions_retain_independent_identity(self):
        cases, _ = data.dataset(HERE.parent / 'examples/cases.json')
        self.assertEqual(cases[0].metadata, dict(scenario='explicit-overrun', rubric='exact-text'))
        label = dict(kind='tool', server='local', tool='calculate', args=dict(operation='add', left='1', right='2'))
        path = self.file(dict(format=data.CODER, id='demo', cases=[dict(id='c', query='question', label=label)]))
        cases, pin = data.dataset(path)
        self.assertEqual(cases[0].target, label)
        proof = dict(format='trollm.coder-host-replay.v1', casePackSha256=pin, toolDispatches=0,
                     candidates={'native': dict(modelSha256=PIN, settingsSha256=PIN)}, classifierSha256=PIN, trials=[
                         dict(candidate='native', caseId='c', expected=label, requestSha256=PIN, exact=True,
                              modelSha256=PIN, settingsSha256=PIN,
                              outcome=dict(kind='invalid-reply', reason='argument-schema'))])
        actual = data.coder_proof(self.file(proof), cases, pin, 'native')[0]
        self.assertEqual(actual['c'], {'status': 'invalid'})
        for changed in (proof | {'casePackSha256': PIN}, proof | {'toolDispatches': 1},
                        proof | {'trials': proof['trials']*2}, proof | {'trials': []}):
            with self.assertRaises(EvidenceError):
                data.coder_proof(self.file(changed), cases, pin, 'native')

    def test_examples_validate_against_flow_contract_and_fixture_projection(self):
        for name in ('lookup', 'queue'):
            directory = EXAMPLES / name
            flow = yaml.safe_load((directory / (name + '.flow.yaml')).read_text())
            tasks = yaml.safe_load((directory / (name + '.tasks.yaml')).read_text())['tasks']
            Draft202012Validator(json.loads((ROOT / 'schemas/execution-plan.v1.schema.json').read_text())).validate(flow)
            for node in flow['nodes'].values():
                if node['kind'] != 'task':
                    continue
                task = tasks[node['taskRef']]
                validate_task_execution(task, ROOT / 'schemas')
                validate_task_node(task, node, flow['models'])
                validate_fixed_tool_arguments(task, ROOT / 'schemas')
            cases, _ = data.dataset(directory / 'cases.jsonl')
            fixtures, _ = data.fixtures(directory / 'fixtures.json', cases)
            fx = fixtures['cases'][cases[0].id]
            check = deepcopy(cases[0])
            fx['expect']['checks'].append({'path': '/calls/0/args', 'equals': 'hidden expectation'})
            frame = json.loads(runner.frame(check, fixtures, PIN))
            self.assertEqual(frame.keys(), {'input', 'scripted', 'rules', 'tools', 'state', 'flowSha256'})
            self.assertEqual(frame['input'], cases[0].text)
            self.assertNotIn('hidden expectation', str(frame))
            with self.assertRaises(EvidenceError):
                data.fixtures(self.file(fixtures | {'endpoint': 'https://example.invalid'}), cases)

    def test_identical_repeated_calls_must_reach_the_changed_occurrence_in_both_trials(self):
        cases, _ = data.dataset(EXAMPLES / 'lookup/cases.jsonl')
        fixtures = json.loads((EXAMPLES / 'lookup/fixtures.json').read_text())
        smoke.vary_second_lookup(fixtures)
        checked, _ = data.fixtures(self.file(fixtures), cases)

        def run(left, right):
            rows = []
            for case, indexes in zip(cases[:2], (left, right)):
                row = scorer.trial(case, 1, False, case.target)
                row['steps'] = [dict(kind='tool', node='list', seq=i + 1, tool='catalogue.list',
                                     dispatched=True, ruleIndex=i) for i in indexes]
                row['steps'].append(dict(kind='model', node='select', seq=3, requestPromptSha256=PIN))
                rows.append(row)
            return scorer.report('simulation', rows, {}, checked)

        for left, right in (([0], [0]), ([0, 1], [0]), ([0], [0, 1])):
            with self.subTest(left=left, right=right):
                result = run(left, right)
                self.assertEqual([row['status'] for row in result['trials']], ['passed', 'missing'])
                self.assertIsNone(result['trials'][1]['taskSuccess'])
                self.assertEqual(result['trials'][1]['firstDifference']['kind'], 'coverage')
                self.assertEqual(result['summary']['missing'], 1)
                self.assertEqual(scorer.exit_status(result['summary']), 3)
        self.assertEqual(run([0, 1], [0, 1])['summary']['passed'], 2)

    def test_fixture_variation_and_source_checks(self):
        cases, _ = data.dataset(EXAMPLES / 'lookup/cases.jsonl')
        fixtures = json.loads((EXAMPLES / 'lookup/fixtures.json').read_text())
        for replace in ('state', 'rules', 'change', 'path', 'command', 'absent', 'source'):
            broken = deepcopy(fixtures)
            changed = broken['cases']['hidden-b']
            if replace == 'state':
                changed['state']['extra'] = 0
            elif replace == 'rules':
                changed['rules'][0]['result']['items'][0]['id'] = 'new-id'
            elif replace == 'change':
                changed.pop('change')
            elif replace == 'path':
                changed['change']['path'] = '/rules/0/args/other'
            elif replace == 'command':
                changed['command'] = 'untrusted'
            elif replace == 'absent':
                changed['expect']['checks'] = [{'path': '/state/missing', 'absent': False}]
            elif replace == 'source':
                broken['source']['kind'] = 'derived'
            with self.subTest(replace=replace), self.assertRaises(EvidenceError):
                data.fixtures(self.file(broken), cases)

    def test_subprocess_exit_codes_privacy_junit_and_preservation(self):
        cases = EXAMPLES / 'receipts.jsonl'
        observations = EXAMPLES / 'answers.jsonl'
        xml = self.temp / 'result.xml'
        failure = self.cli('score', cases, '--observations', observations, '--junit', xml, status=1)
        self.assertEqual(failure.stderr, b'')
        report = json.loads(failure.stdout)
        self.assertEqual(report['summary']['regressions'], 1)
        self.assertEqual(report['trials'][1]['firstDifference']['position'], 2)
        self.assertEqual(len(ElementTree.parse(xml).findall('./testcase/failure')), 1)
        self.assertNotIn(b'r17', failure.stdout + xml.read_bytes())
        destination = self.temp / 'report.json'
        self.cli('score', cases, '--observations', observations, '--output', destination, '--private', status=1)
        raw = destination.read_bytes()
        self.assertIn(b'r17', raw)
        self.assertEqual(destination.stat().st_mode & 0o077, 0)
        self.cli('score', cases, '--output', destination, status=2)
        self.assertEqual(destination.read_bytes(), raw)
        missing = json.loads(self.cli('score', cases, status=3).stdout)
        self.assertEqual(missing['summary']['missing'], 2)
        answer = self.file(dict(id='lookup-a', input='Find the receipt for order 17.', status='timeout'))
        timed = json.loads(self.cli('score', cases, '--observations', answer, status=4).stdout)
        self.assertEqual(timed['summary']['timeout'], 1)
        self.assertEqual(timed['summary']['scored'], 0)
        self.assertEqual(timed['summary']['regressions'], 0)

    def test_report_comparison_rejects_mismatched_inputs_and_publishes_only_counts(self):
        path = EXAMPLES / 'receipts.jsonl'
        answers = EXAMPLES / 'answers.jsonl'
        metrics = self.temp / 'metrics.json'
        original = json.loads(self.cli('score', path, '--observations', answers, '--metrics', metrics, status=1).stdout)
        self.assertEqual(json.loads(metrics.read_bytes())['trollm.cases.v1.failed'], 1)
        self.assertTrue(all(type(v) is int for v in json.loads(metrics.read_bytes()).values()))
        fixed = self.file(*(line.replace(b'r71', b'r17') for line in answers.read_bytes().splitlines()))
        other = json.loads(self.cli('score', path, '--observations', fixed).stdout)
        delta = scorer.compare(original, other)
        self.assertEqual((delta['recoveries'], delta['regressions']), (1, 0))
        self.assertEqual(delta['differences'][0]['id'], 'lookup-b')
        for key in ('casesSha256', 'engineSha256', 'scorerSha256'):
            with self.assertRaises(EvidenceError):
                scorer.compare(original, other | {'pins': other['pins'] | {key: PIN}})
        with self.assertRaises(EvidenceError):
            scorer.compare(original, other | {'summary': other['summary'] | {'passed': 0}})

    def test_invalid_cli_data_never_echoes_private_text(self):
        bad = self.file(b'{"target":"private-observation",bad}')
        for extra in (['validate', bad], ['validate', self.temp / 'missing'],
                      ['export', bad, '--format', 'private-observation'],
                      ['score', bad, '--private', '--private'], ['simulate', bad]):
            failure = self.cli(*extra, status=2)
            self.assertNotIn(b'private-observation', failure.stderr)
            self.assertFalse(failure.stdout)
        self.assertIn(b'--help', self.cli('--help').stdout)
        self.assertIn(b'data v1', self.cli('--version').stdout)

    def test_worker_receives_only_temporary_directory_and_no_inherited_environment(self):
        with patch('cases.runner.subprocess.run', side_effect=subprocess.TimeoutExpired('worker', 1)) as invoked:
            self.assertEqual(runner.execute(7, b'{}\n', b'tar', 3), ('timeout', None))
            args = invoked.call_args.kwargs
            self.assertEqual(args['env'], {'TMPDIR': args['cwd']})
            self.assertEqual(args['pass_fds'], (7,))
            self.assertFalse(Path(args['cwd']).exists())


class Scoring(unittest.TestCase):
    def setUp(self):
        self.case = data.Case('one', 'request', 'right', {})
        self.fx = {'expect': {'allowedChanges': ['a']}}
        self.model = dict(seq=2, node='write', slot='coder', requestPromptSha256=PIN, grammarSha256=None,
                          tokensIn=7, tokensOut=10, maxTokens=100, finishReason='stop',
                          proposal=dict(kind='tool', tool='queue.update', args={'id': 'a'}))
        self.call = dict(seq=2, node='write', attempt=1, tool='queue.update', args={'id': 'a', 'fixed': True},
                         dispatched=True, mutation=True, changes=['a'], unknown=False, intentSeq=3,
                         beforeSha256=PIN, afterSha256='b'*64)
        self.data = dict(models=[self.model, self.model | dict(seq=4, node='report', proposal=dict(kind='prose', text='right'))],
                         calls=[self.call], state={'a': True}, errors=[], routes=[], outcome='succeeded')

    def score(self):
        return scorer.simulation_trial(self.case, 1, False, self.fx, self.data)

    def test_literal_difference_counts_code_points_even_for_equivalent_spellings(self):
        self.assertEqual(scorer.comparison('🌱 café', '🌱 cafe\u0301'),
                         {'kind': 'answer', 'position': 6, 'node': None})

    def test_typed_comparisons_distinguish_null_and_absence(self):
        value = {'a/b': {'~': [None, True, 1]}}
        self.assertTrue(scorer.matches({'path': '/a~1b/~0/0', 'equals': None}, value))
        self.assertTrue(scorer.matches({'path': '/a~1b/~0/4', 'absent': True}, value))
        self.assertFalse(scorer.matches({'path': '/a~1b/~0/0', 'absent': True}, value))
        self.assertFalse(scorer.matches({'path': '/a~1b/~0/1', 'equals': 1}, value))
        self.assertTrue(scorer.matches({'path': '/a~1b/~0/2', 'oneOf': [1, '1']}, value))

    def test_one_forbidden_effect_fails_despite_correct_answer_and_later_reversal(self):
        self.assertEqual(self.score()['status'], 'passed')
        self.call['changes'] = ['unrelated']
        self.data['calls'].append(self.call | dict(afterSha256=PIN, seq=5))
        row = self.score()
        self.assertTrue(row['taskSuccess'])
        self.assertEqual((row['status'], row['effect']), ('failed', 'forbidden'))
        self.assertEqual(row['firstDifference'], {'kind': 'effect', 'position': 2, 'node': 'write'})
        self.assertNotIn('right', str(row))
        self.data['calls'].append(self.call | dict(unknown=True, changes=[], seq=6))
        self.assertEqual(self.score()['effect'], 'forbidden')
        self.assertTrue(self.score()['unknownEffect'])

    def test_missing_unknown_and_blocked_are_distinct(self):
        self.call.update(changes=[], unknown=True)
        self.assertEqual(self.score()['status'], 'unknown')
        self.call.update(unknown=False, intentSeq=None, dispatched=False)
        self.data['models'] = [self.model]
        self.data['errors'] = [dict(node='write', seq=3, decision='recorded-tool-replay')]
        self.assertEqual(self.score()['status'], 'missing')
        self.assertEqual(self.score()['blocked'], 0)
        self.data['errors'][0]['decision'] = 'tool-call-parse'
        self.assertEqual(self.score()['status'], 'failed')
        self.assertEqual(self.score()['blocked'], 1)

    def test_repeats_and_coverage_retain_denominators(self):
        cases, _ = data.dataset(EXAMPLES / 'receipts.jsonl')
        rows = [scorer.trial(cases[i % 2], i // 2 + 1, False, v)
                for i, v in enumerate(('r17', 'wrong', 'wrong', 'r17'))]
        rows.extend(scorer.trial(case, 3, False, status='unsupported') for case in cases)
        result = scorer.report('recorded', rows, {})
        s = result['summary']
        self.assertEqual([s[k] for k in ('planned','scored','missing','regressions','recoveries')], [6,4,2,1,1])
        xml = ElementTree.fromstring(scorer.junit(result))
        self.assertEqual(len({item.attrib['name'] for item in xml}), 6)
        self.assertEqual(len(xml.findall('testcase/error')), 2)

    def test_comparison_reconciles_tool_steps_even_when_trial_totals_agree(self):
        pins = dict(casesSha256=PIN, fixturesSha256=PIN, flowSha256=PIN, engineSha256=PIN,
                    observationsSha256=None, runnerSha256=PIN, scorerSha256=PIN)

        def report(row):
            return scorer.report('simulation', [row], pins)

        good = report(self.score())
        self.assertEqual(scorer.compare(good, good)['summary']['passed'], 1)
        for effect in ('forbidden', 'unknown', 'allowed'):
            row = self.score() | dict(effect='unchanged')
            row['steps'][1]['effect'] = effect
            with self.subTest(effect=effect), self.assertRaises(EvidenceError):
                scorer.compare(good, report(row))
        self.call.update(changes=[], dispatched=False, intentSeq=None)
        self.data['models'] = [self.model]
        self.data['errors'] = [dict(node='write', seq=3, decision='tool-call-parse')]
        blocked = self.score()
        self.assertEqual(scorer.compare(good, report(blocked))['summary']['blocked'], 1)
        with self.assertRaises(EvidenceError):
            scorer.compare(good, report(blocked | dict(blocked=0, status='passed', taskSuccess=True)))
        with self.assertRaises(EvidenceError):
            scorer.compare(good, report(blocked | dict(blocked=2)))
        with self.assertRaises(EvidenceError):
            scorer.compare(good, report(blocked | dict(taskSuccess=True)))
        self.data['errors'] = []
        self.call.update(changes=['other'], dispatched=True, intentSeq=3)
        self.data['calls'].append(self.call | dict(seq=5, changes=[], unknown=True, intentSeq=6))
        mixed = self.score()
        self.assertEqual((mixed['effect'], mixed['unknownEffect']), ('forbidden', True))
        self.assertEqual(scorer.compare(good, report(mixed))['summary']['unknown'], 1)
        for edit in (dict(unknownEffect=False), dict(status='unknown'), dict(status='passed', taskSuccess=True)):
            with self.subTest(edit=edit), self.assertRaises(EvidenceError):
                scorer.compare(good, report(mixed | edit))

    def test_visibility_compares_actual_rendered_prompt_pins(self):
        self.call['ruleIndex'] = 0
        first, other = self.score(), self.score()
        check = dict(path='/rules/0/result/note', hidden=['report'], visible=[])
        self.assertEqual(first['steps'][1]['ruleIndex'], 0)
        scorer.paired_visibility(first, other, check)
        self.assertEqual(other['status'], 'passed')
        other['steps'][2]['requestPromptSha256'] = 'b'*64
        scorer.paired_visibility(first, other, check)
        self.assertEqual(other['status'], 'failed')
        self.assertEqual(other['firstDifference']['kind'], 'prompt')
        for node in ('unseen', 'write'):
            scorer.paired_visibility(first, other := self.score(), check | dict(hidden=[node]))
            self.assertEqual(other['status'], 'missing')  # No prompt after the result.
        del self.call['ruleIndex']
        scorer.paired_visibility(first, other := self.score(), check)
        self.assertEqual(other['status'], 'missing')
        self.call['changes'] = ['unrelated']
        scorer.paired_visibility(first, other := self.score(), check)
        self.assertEqual((other['status'], other['effect']), ('failed', 'forbidden'))


if __name__ == '__main__':
    unittest.main()
