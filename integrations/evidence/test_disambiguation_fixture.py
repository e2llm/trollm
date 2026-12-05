import copy
import hashlib
import io
import json
from pathlib import Path
import runpy
import tarfile
import unittest

import protocol


HERE = Path(__file__).resolve().parent / 'examples' / 'disambiguation'
build = runpy.run_path(str(HERE / 'make_bundle.py'))['build']


class SourceFixtureTest(unittest.TestCase):
    def test_independent_labels_never_enter_inference(self):
        pack, _ = protocol.load_pack(HERE / 'cases.json')
        archive = build(pack)
        reviewed = copy.deepcopy(pack)
        for case in reviewed['cases']:
            case['reference'] = 'another reviewed reference'
        self.assertEqual(build(reviewed), archive)
        reviewed['cases'][0]['query'] += '?'
        self.assertNotEqual(build(reviewed), archive)
        with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as tar:
            files = {m.name: tar.extractfile(m).read() for m in tar}
        manifest = json.loads(files.pop('manifest.json'))
        self.assertEqual({m['path']: m['sha256'] for m in manifest['files']},
                         {name: hashlib.sha256(data).hexdigest() for name, data in files.items()})
        plan = json.loads(files[manifest['entryFlow']])
        tasks = json.loads(files[manifest['taskRegistry']])['tasks']
        self.assertEqual(plan['mcp'], {'servers': [], 'policies': {}})
        self.assertEqual([plan['entryStep'], len(tasks)], [pack['cases'][0]['id'], 8])
        for index, case in enumerate(pack['cases']):
            key = case['id']
            task = tasks[key]
            target = pack['cases'][index + 1]['id'] if index + 1 < len(pack['cases']) else 'done'
            self.assertEqual(plan['nodes'][key], {'kind': 'task', 'taskRef': key, 'onVerified': target})
            self.assertEqual((task['model'], task['tools'], files[task['prompt']]),
                             ('reasoner', [], case['query'].encode()))
            self.assertEqual((task['maxOutputTokens'], task['generationTimeoutS']), (64, 120))


if __name__ == '__main__':
    unittest.main()
