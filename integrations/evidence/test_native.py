import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

import native


def journal(events):
    rows = [dict(type='run_started', seq=1), *events]
    return b''.join(json.dumps(dict(runId='private-run', ts=0, **r)).encode() + b'\n' for r in rows)


class NativeTest(unittest.TestCase):
    def test_measured_data_and_correlation_keep_private_content_local(self):
        call = dict(callContext=dict(epoch='private-epoch', attempt=1, call=1), server='private-service',
                    tool='private-tool', taskRef='private-task', node='private-node')
        raw = journal([
            dict(seq=2, type='model_call', slot='private-slot', ms=0, tokensIn=5, tokensOut=None,
                 diagnostics=dict(loadMs=123, preparationAsync=True, preparationWaitMs=0, settings=dict(configuredContextTokens=512, engine='private-engine'))),
            dict(seq=3, type='tool_call_intent', argsSha256='a'*64, args={'content': 'private-arg'}, **call),
            dict(seq=4, type='direct_tool_step'),
            dict(seq=5, type='tool_call_result', intentSeq=3, argsHash='a'*64, **call),
            dict(seq=6, type='tool_call_intent', **call),
            dict(seq=8, type='tool_call_result', intentSeq=6, **{**call, 'node': 'other-node'}),
            dict(seq=9, type='model_call')])
        rows = native.observations(raw, 'device', 'S21')
        self.assertEqual(len(rows), 5)
        self.assertEqual(len({r['id'] for r in rows}), 5)
        self.assertNotIn('private-', json.dumps(rows))
        self.assertEqual(rows[0]['source']['sha256'], hashlib.sha256(raw).hexdigest())
        self.assertEqual(rows[0]['data']['outcome'], 'unknown')
        self.assertEqual(rows[1]['data']['metrics'], dict(executorCallMs=0, inputTokens=5, loadMs=123, preparationWaitMs=0))
        self.assertIs(rows[1]['data']['preparationAsync'], True)
        self.assertEqual(rows[-1]['data']['metrics'], {})
        self.assertEqual(rows[2]['data'], dict(check='mutationEffect', basis='toolResult', outcome='unknown', resultSeq=5))
        self.assertEqual(rows[3]['data']['basis'], 'intent')
        self.assertTrue(all(row['event']['stream'] == 'main' for row in rows))
        self.assertEqual(native.observations(raw, 'device', 'S21'), rows)

    def test_arg_hash_disagreement_cannot_link_an_intent(self):
        common = dict(callContext=dict(epoch='e', attempt=1, call=1), server='svc',
                      tool='write', taskRef='task', node='node')
        for returned_sha in ('b'*64, None):
            raw = journal([dict(type='tool_call_intent', seq=2, argsSha256='a'*64, **common),
                           dict(type='tool_call_result', seq=3, intentSeq=2, argsHash=returned_sha, **common)])
            self.assertEqual(native.observations(raw, 'fixture')[1]['data'],
                             dict(check='mutationEffect', outcome='unknown', basis='intent'))

    def test_bad_late_event_and_sequence_fail_without_output(self):
        for events in [[dict(seq=2, type='model_call', tokensIn=-1)], [dict(seq=1, type='tool_call_intent')],
                       [dict(seq=2, type='model_call'), dict(seq=3, type='private-unknown')]]:
            p = subprocess.run([sys.executable, str(Path(native.__file__)), '-', '--kind', 'host'],
                               input=journal(events), capture_output=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertFalse(p.stdout)
            self.assertNotIn(b'private-', p.stderr)

    def test_real_first_sampled_token_zero_and_unknown_effect(self):
        io = dict(format='trollm.model-io.v1', maxTokens=5, maxDuration=None, stopSha256=[],
                  firstSampledTokenMs=0, response={'sha256': '1'*64, 'utf8Bytes': 0})
        raw = journal([dict(seq=2, type='model_call', modelIo=io, taskRef='task', failed=False,
                            requestPromptSha256='0'*64, requestPromptUtf8Bytes=3, grammarSha256=None)])
        rows = native.observations(raw, 'host')
        self.assertEqual(rows[-1]['data']['metrics'], {'firstSampledTokenMs': 0})
        self.assertEqual(rows[0]['data']['outcome'], 'pass')


if __name__ == '__main__':
    unittest.main()
