import hashlib
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from evalhub.reconcile import reconcile
from protocol import EvidenceError, canonical

HERE = Path(__file__).resolve().parent


def sha(data):
    return hashlib.sha256(data).hexdigest()


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.pack = {'format': 'trollm.case-pack.v1', 'id': 'scripted-inspect-check',
                     'cases': [{'id': case, 'scenario': case, 'query': f'Fixture query {case}',
                                'reference': answer, 'rubric': 'exact-text'}
                               for case, answer in (('match', 'A.'), ('wrong', 'B.'), ('timed-out', 'C.'))]}
        self.rows = [
            {'caseId': 'match', 'outcome': 'response', 'correct': True, 'response': 'A.', 'model': 'scripted', 'finishReason': 'stop'},
            {'caseId': 'wrong', 'outcome': 'response', 'correct': False, 'response': 'A.', 'model': 'scripted', 'finishReason': 'stop'},
            {'caseId': 'timed-out', 'outcome': 'timeout', 'correct': False},
        ]
        self.receipt = {'jobId': '08933279-a5bc-4ad8-b81e-418e7c468d5e', 'state': 'completed',
                        'casePackSha256': sha(canonical(self.pack)), 'settings': {},
                        'settingsSha256': sha(b'{}'), 'modelAlias': 'scripted', 'modelSha256': 'a' * 64,
                        'servingRuntimeRevision': 'scripted', 'evalhubVersion': 'scripted',
                        'numExamplesEvaluated': 3, 'metric': {'name': 'exact_text/accuracy', 'value': 1 / 3}}

    def check_fixture(self):
        with TemporaryDirectory() as work:
            case_bytes = b''.join(canonical(row) + b'\n' for row in self.rows)
            base = Path(work)
            pack_file, case_file, receipt_file = base / 'pack.json', base / 'cases.jsonl', base / 'receipt.json'
            self.receipt['caseResultsSha256'] = sha(case_bytes)
            pack_file.write_bytes(canonical(self.pack))
            case_file.write_bytes(case_bytes)
            receipt_file.write_bytes(canonical(self.receipt))
            return reconcile(pack_file, case_file, receipt_file)

    def test_completed_job(self):
        quality, observations = self.check_fixture()
        self.assertEqual((quality['attempted'], quality['answered'], quality['correct']), (3, 2, 1))
        self.assertEqual((quality['timeout'], quality['casesWithoutSemanticOutcome']), (1, 0))
        self.assertEqual(quality['sourceKind'], 'hosted')
        self.assertEqual(observations[0]['data']['response'], self.rows[0]['response'])

    def test_truncated_answer_cannot_pass(self):
        self.rows[0]['finishReason'] = 'length'
        with self.assertRaisesRegex(EvidenceError, 'normally completed'):
            self.check_fixture()

    def test_missing_case_receipt(self):
        self.rows.pop()
        with self.assertRaisesRegex(EvidenceError, 'Missing case receipt'):
            self.check_fixture()

    def test_duplicate_case_receipt(self):
        self.rows.append(self.rows[0])
        with self.assertRaisesRegex(EvidenceError, 'duplicate case identity'):
            self.check_fixture()

    def test_retained_answer_differs_from_provider_score(self):
        self.rows[0]['response'] += ' '
        with self.assertRaisesRegex(EvidenceError, 'literal equality disagree'):
            self.check_fixture()

    def test_outcome_and_response_must_agree(self):
        self.rows[2]['response'] = 'C.'
        with self.assertRaisesRegex(EvidenceError, 'outcome and response disagree'):
            self.check_fixture()

    def test_provider_denominator_mismatch(self):
        self.receipt['numExamplesEvaluated'] = 2
        with self.assertRaisesRegex(EvidenceError, 'sample count differs'):
            self.check_fixture()

    def test_provider_score_mismatch(self):
        self.receipt['metric']['value'] = 2 / 3
        with self.assertRaisesRegex(EvidenceError, 'protocol accuracy differ'):
            self.check_fixture()

    def test_different_job_has_different_trial_identity(self):
        _, first = self.check_fixture()
        self.receipt['jobId'] = '0e1e6a4f-418e-46de-af33-1b6822ba47c2'
        _, second = self.check_fixture()
        self.assertNotEqual(first[0]['trial']['id'], second[0]['trial']['id'])

    def test_cli_error_omits_private_paths(self):
        with TemporaryDirectory() as work:
            missing = Path(work) / 'private.json'
            result = subprocess.run([sys.executable, str(HERE / 'reconcile.py'), str(missing),
                                     str(missing), str(missing)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(str(missing), result.stderr)
        self.assertNotIn('Traceback', result.stderr)
