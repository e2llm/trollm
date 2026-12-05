import copy
import json
from pathlib import Path
import tempfile
import unittest

from jsonschema import Draft202012Validator
import protocol


HERE = Path(__file__).resolve().parent
CASES = HERE / 'examples/cases.json'
ROWS = HERE / 'examples/observations.jsonl'


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.pack, self.digest = protocol.load_pack(CASES)
        self.rows = protocol.load_records(ROWS, self.pack, self.digest)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'input'

    def load(self, rows):
        self.path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        return protocol.load_records(self.path, self.pack, self.digest)

    def test_schemas_and_synthetic_summaries(self):
        for file, values in [('evaluation-case-pack', [self.pack]), ('evaluation-evidence', self.rows)]:
            schema = json.loads((protocol.ROOT / 'schemas' / (file + '.v1.schema.json')).read_bytes())
            Draft202012Validator.check_schema(schema)
            for value in values:
                Draft202012Validator(schema).validate(value)
        result = protocol.report(self.pack, self.rows, ('baseline', 'candidate'))
        report = result['semanticQuality']
        self.assertEqual((report['candidates']['baseline']['correct'], report['candidates']['candidate']['correct']), (2, 3))
        self.assertEqual((report['paired']['wins'], report['paired']['losses'], report['paired']['ties']), (2, 1, 1))
        self.assertEqual(report['paired']['differencePercentagePoints'], 25.0)
        self.assertEqual(result['deviceFitness']['bySource']['fixture']['coverage']['firstSampledTokenMs'], 1)
        self.assertEqual(result['executionIntegrity']['checks']['mutationEffect'], {'unknown': 1, 'pass': 1})
        self.assertEqual(result['executionIntegrity']['bySourceAndBasis']['fixture']['mutationEffect']['observedEffect'], {'pass': 1})
        self.assertNotIn(self.pack['cases'][0]['query'], json.dumps(result))

    def test_pack_binding_and_content_limits(self):
        self.path.write_text(json.dumps(self.pack, indent=5, sort_keys=True))
        self.assertEqual(protocol.load_pack(self.path)[1], self.digest)
        self.pack['cases'][0]['query'] += ' '
        self.path.write_text(json.dumps(self.pack))
        changed, new_digest = protocol.load_pack(self.path)
        with self.assertRaises(protocol.EvidenceError):
            protocol.load_records(ROWS, changed, new_digest)
        for query in [' ', '🚲' * 17000]:
            changed['cases'][0]['query'] = query
            self.path.write_text(json.dumps(changed))
            with self.assertRaises(protocol.EvidenceError):
                protocol.load_pack(self.path)

    def test_reimport_and_different_repeats(self):
        self.assertEqual(protocol.load_records([ROWS, ROWS], self.pack, self.digest), self.rows)
        extra = copy.deepcopy(self.rows[0])
        extra['trial'].update(id='other-repeat', repeat=2)
        extra['id'] = 'repeated-observation'
        result = protocol.report(self.pack, self.load([*self.rows, extra]), ('baseline', 'candidate'))
        self.assertEqual(result['semanticQuality']['paired']['baselineOnly'], 1)
        self.assertEqual(result['semanticQuality']['candidates']['baseline']['distinctCases'], 4)

    def test_reject_collision_claims_and_false_certainty(self):
        base = self.rows[0]
        for key, sample in [
            ('observation ID', {**base, 'data': {'outcome': 'error'}}),
            ('multiple results', {**base, 'id': 'other'}),
            ('case slot', {**base, 'id': 'other', 'trial': {**base['trial'], 'id': 'other-trial'}}),
            ('case pin', {**base, 'trial': {**base['trial'], 'casePackSha256': 'b' * 64}}),
        ]:
            with self.subTest(key=key), self.assertRaises(protocol.EvidenceError):
                self.load([base, sample])
        for field in ['modelSha256', 'settingsSha256', 'flowSha256']:
            row = copy.deepcopy(self.rows[1])
            row['trial'][field] = 'a' * 64
            with self.subTest(key=field), self.assertRaises(protocol.EvidenceError):
                self.load([base, row])
        for data in [dict(check='mutationEffect', basis='intent', outcome='pass'),
                     dict(check='mutationEffect', basis='toolResult', outcome='unknown', resultSeq=1),
                     dict(check='journalSequence', basis='journal', outcome='pass', sequenceGaps=1)]:
            row = {**base, 'axis': 'executionIntegrity', 'data': data}
            with self.assertRaises(protocol.EvidenceError):
                self.load([row])

    def test_absolute_scores_on_the_shared_cohort(self):
        shared = [r for r in self.rows if r['id'] in
                  ('answer-baseline-over', 'answer-candidate-over', 'answer-baseline-within')]
        result = protocol.report(self.pack, shared, ('baseline', 'candidate'))['semanticQuality']['paired']
        self.assertEqual((result['trials'], result['baselineCorrect'], result['candidateCorrect']), (1, 1, 1))
        self.assertEqual((result['ties'], result['baselineOnly'], result['candidateOnly']), (1, 1, 0))

    def test_measurement_only_trial_is_visible(self):
        rows = [r for r in self.rows if r['id'] != 'answer-baseline-over']
        coverage = protocol.report(self.pack, rows)['semanticQuality']['trialCoverage']['baseline']
        self.assertEqual(coverage, {'observedTrials': 4, 'withoutSemanticOutcome': 1, 'unobservedCases': 0})

    def test_no_comparable_trials_or_invented_wins(self):
        semantic = [r for r in self.rows if r['axis'] == 'semanticQuality']
        rows = [semantic[0], semantic[-1]]
        q = protocol.report(self.pack, rows, ('baseline', 'candidate'))['semanticQuality']
        self.assertEqual(q['paired']['trials'], 0)
        self.assertIsNone(q['paired']['differencePercentagePoints'])
        self.assertEqual(q['candidates']['candidate']['casesWithoutSemanticOutcome'], 3)

    def test_vendor_measurements_cannot_be_trials_or_events(self):
        fit = copy.deepcopy(next(r for r in self.rows if r['axis'] == 'deviceFitness'))
        fit.pop('trial', None)
        fit['source'] = dict(kind='vendorReference', name='catalog', sha256='a'*64, revision='v1')
        self.load([fit])
        for extra in [{'event': {'seq': 1, 'stream': 'main'}}, {'trial': self.rows[0]['trial']}]:
            with self.assertRaises(protocol.EvidenceError):
                self.load([{**fit, **extra}])
        for metric in [-1, False, 10**500]:
            fit['data']['metrics'] = {'executorCallMs': metric}
            with self.assertRaises(protocol.EvidenceError):
                self.load([fit])

    def test_duplicate_json_fields(self):
        self.path.write_text('{"format":"hello","format":"other"}\n')
        with self.assertRaises(protocol.EvidenceError):
            protocol.load_records(self.path)


if __name__ == '__main__':
    unittest.main()
