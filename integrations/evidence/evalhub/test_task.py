"""Optional Inspect adapter checks; model transport stays in memory."""
import importlib.util
import hashlib
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from protocol import EVALHUB_PROFILE, EvidenceError, canonical, evalhub_task_profile


PROFILE = {'format': EVALHUB_PROFILE, 'maxTokens': 24, 'temperature': 0.0, 'topP': 1.0,
           'seed': None, 'requestTimeoutSeconds': 120}


class RequestProfileTest(unittest.TestCase):
    def test_exact_canonical_profile(self):
        raw = canonical(PROFILE)
        fingerprint = hashlib.sha256(raw).hexdigest()
        self.assertEqual(evalhub_task_profile(raw.decode(), fingerprint), PROFILE)
        with self.assertRaisesRegex(EvidenceError, 'fingerprint'):
            evalhub_task_profile(raw.decode(), '0' * 64)
        with self.assertRaisesRegex(EvidenceError, 'canonical'):
            evalhub_task_profile(raw.decode() + ' ', fingerprint)

    def test_provider_decoded_profile_still_validates_the_pin(self):
        fingerprint = hashlib.sha256(canonical(PROFILE)).hexdigest()
        self.assertEqual(evalhub_task_profile(json.loads(canonical(PROFILE)), fingerprint), PROFILE)
        with self.assertRaisesRegex(EvidenceError, 'fingerprint'):
            evalhub_task_profile(PROFILE | {'temperature': 0}, fingerprint)

    def test_unbounded_and_incorrect_types_are_refused(self):
        for name, values in {'maxTokens': (True, 24.0, 1025), 'temperature': (True, 2.1),
                             'topP': (False, 0.0), 'seed': (True, -1, 2**31),
                             'requestTimeoutSeconds': (120.0, 181)}.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    raw = canonical(PROFILE | {name: value})
                    with self.assertRaises(EvidenceError):
                        evalhub_task_profile(raw.decode(), hashlib.sha256(raw).hexdigest())


@unittest.skipUnless(importlib.util.find_spec('inspect_ai'), 'optional Inspect SDK is unavailable')
class InspectTaskTest(unittest.TestCase):
    def complete(self, body, profile=None):
        from . import disambiguation_task as adapter

        raw = None if profile is None else canonical(profile)
        generation, timeout = adapter.request_options(
            None if raw is None else raw.decode(), None if raw is None else hashlib.sha256(raw).hexdigest())
        with patch.object(adapter, 'HTTPConnection') as connection:
            response = connection.return_value.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = json.dumps(body).encode()
            result = adapter.complete('A synthetic question', urlsplit('http://localhost:8080/v1'),
                                      'example-test-token', 'scripted-model', generation, timeout)
            connection.assert_called_once_with('localhost', 8080, timeout=120 if profile else 20)
            args = connection.return_value.request.call_args.args
            self.assertEqual(args[:2], ('POST', '/v1/chat/completions'))
            sent = json.loads(args[2])
            self.assertEqual(sent['model'], 'scripted-model')
            self.assertEqual(sent['messages'], [{'role': 'user', 'content': 'A synthetic question'}])
            self.assertNotIn('tools', sent)
            self.assertEqual(sent['max_tokens'], 24 if profile else 64)
            self.assertEqual(sent.get('seed'), None if profile else 42)
            self.assertEqual(('seed' in sent), profile is None)
            self.assertIs(sent['stream'], False)
            return result

    def test_profile_projects_exact_generation_without_inventing_seed(self):
        body = {'model': 'scripted-model',
                'choices': [{'message': {'content': 'Choose option B.'}, 'finish_reason': 'stop'}]}
        self.assertEqual(self.complete(body, PROFILE)['outcome'], 'response')

    def test_accepts_stopped_text_despite_unknown_optional_usage(self):
        body = {'model': 'scripted-model', 'usage': ['unavailable'],
                'choices': [{'message': {'content': 'Choose option B.'}, 'finish_reason': 'stop'}]}
        result = self.complete(body)
        self.assertEqual((result['outcome'], result['response']), ('response', 'Choose option B.'))
        self.assertIsNone(result['outputTokens'])

    def test_partial_or_unexpected_model_cannot_score(self):
        body = {'model': 'scripted-model',
                'choices': [{'message': {'content': 'Choose option B.'}, 'finish_reason': 'length'}]}
        result = self.complete(body)
        self.assertEqual(result, {'outcome': 'error', 'finishReason': 'length'})
        body['choices'][0]['finish_reason'] = 'stop'
        body['model'] = 'other-model'
        self.assertEqual(self.complete(body), {'outcome': 'error'})
