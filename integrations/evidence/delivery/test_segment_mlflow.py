from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import segment_mlflow


class Destination:
    def __init__(self):
        self.files = {}
        self.writes = []
        self.fail = False

    def transfer(self, directory, data=None, *, name, limit):
        if data is None:
            return self.files.get((directory, name))
        self.writes.append(name)
        if self.fail:
            raise OSError("connection lost")
        self.files[directory, name] = data


class SegmentDeliveryTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        from test_verify_segment_archive import VerifySegmentArchiveTest
        fixture = VerifySegmentArchiveTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.fixture()
        self.manifest = fixture.manifest_path
        self.pin = segment_mlflow.archive.sha(self.manifest.read_bytes())
        self.proxy = Destination()
        self.run = "a" * 32
        info = SimpleNamespace(run_id=self.run, experiment_id="one", lifecycle_stage="active",
                               artifact_uri="mlflow-artifacts:/one/run/artifacts")
        client = SimpleNamespace(get_experiment_by_name=lambda _: SimpleNamespace(lifecycle_stage="active", experiment_id="one"),
                                 get_run=lambda _: SimpleNamespace(info=info))
        self.target = SimpleNamespace(client=client, experiment_name="fixture", artifact_root="/one",
                                      uri="https://tracking.example.invalid", workspace="test", proxy=self.proxy)

    def send(self, approved=True):
        return segment_mlflow.deliver(self.manifest, self.pin, self.target, self.run, self.root / "state", approved)

    def test_reconciles_every_file_before_publishing_manifest_and_does_not_rewrite(self):
        with self.assertRaises(segment_mlflow.worker.protocol.EvidenceError):
            self.send(False)
        self.assertEqual(self.proxy.writes, [])
        first = self.send()
        self.assertEqual(self.proxy.writes[-1], "manifest.json")
        self.assertEqual(len(self.proxy.writes), first["verifiedFiles"])
        self.assertEqual(self.send(), first)
        self.assertEqual(len(self.proxy.writes), first["verifiedFiles"])
        self.target.artifact_root = "/unrelated"
        with self.assertRaisesRegex(segment_mlflow.worker.protocol.EvidenceError, "outside"):
            self.send()

    def test_unknown_write_is_fenced_and_only_matching_readback_clears_it(self):
        self.proxy.fail = True
        with self.assertRaises(OSError):
            self.send()
        self.proxy.fail = False
        with self.assertRaisesRegex(segment_mlflow.worker.protocol.EvidenceError, "Reconcile"):
            self.send()
        self.assertEqual(len(self.proxy.writes), 1)
        name = self.proxy.writes[0]
        target = ("/one/run/artifacts/trollm-diagnostics/" + self.pin, name)
        self.proxy.files[target] = b"wrong"
        with self.assertRaisesRegex(segment_mlflow.worker.protocol.EvidenceError, "differs"):
            self.send()
        self.proxy.files[target] = (self.manifest.parent / name).read_bytes()
        self.send()
        self.assertEqual(self.proxy.writes.count(name), 1)
