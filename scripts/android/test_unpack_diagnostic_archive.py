from pathlib import Path
import json
import tempfile
import unittest
import zipfile

import test_verify_segment_archive as fixtures
from unpack_diagnostic_archive import EvidenceError, unpack


class DiagnosticZipTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = Path(temp.name)
        fixture = fixtures.VerifySegmentArchiveTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.fixture()
        self.source = fixture.directory
        self.manifest = json.loads(fixture.manifest_path.read_text())
        self.names = [p['file'] for stream in self.manifest['streams'].values() for p in stream['parts']] + ['manifest.json']
        self.zip = self.paths / 'worker.zip'
        self.output = self.paths / 'result'

    def create(self, names, extra=None):
        with zipfile.ZipFile(self.zip, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in names:
                archive.writestr(name, (self.source / name).read_bytes())
            if extra:
                archive.writestr(*extra)

    def test_complete_archive_is_private_and_cannot_replace_output(self):
        self.create(self.names)
        result = unpack(self.zip, self.output)
        self.assertEqual(result['requestsJoinedToReceipts'], 60)
        self.assertEqual((self.output / 'manifest.json').read_bytes(), (self.source / 'manifest.json').read_bytes())
        self.assertEqual((self.output / 'manifest.json').stat().st_mode & 0o777, 0o600)
        with self.assertRaises(EvidenceError):
            unpack(self.zip, self.output)

    def test_refuses_truncated_extra_or_missing_files_without_publishing_a_partial_folder(self):
        for names, extra in ((self.names[1:], None), (self.names[:-1], None),
                             (self.names, ('../outside', b'x')), (self.names, ('main-099.jsonl', b'x'))):
            with self.subTest(extra=extra):
                self.create(names, extra)
                with self.assertRaises((EvidenceError, OSError)):
                    unpack(self.zip, self.output)
                self.assertFalse(self.output.exists())
        self.assertFalse((self.paths / 'outside').exists())
