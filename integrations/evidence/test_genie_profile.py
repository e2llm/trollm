import hashlib
from pathlib import Path
import tempfile
import unittest

import genie_profile
import protocol


class GenieHandoffTest(unittest.TestCase):
    def test_checks_original_files_and_supported_backend(self):
        metrics = {name: {"value": 1, "unit": "fixture-unit"} for name in genie_profile.METRICS}
        query = {"type": "GenieDialog_query", "duration": 3, "start": 2, "stop": 5} | metrics
        version = {"major": 1, "minor": 0, "patch": 0}
        raw = {
            "header": {"header_version": version, "version": version, "artifact_type": "test-profile"},
            "metadata": {"timestamp": 1},
            "components": [{"name": "test dialog", "type": "dialog", "events": [query]}],
        }
        config = {"dialog": {"context": {"size": 2048}, "engine": {"backend": {"type": "QnnHtp"}}}}
        with tempfile.TemporaryDirectory() as directory:
            files = {name: Path(directory) / name for name in genie_profile.DIGESTS}
            for name, path in files.items():
                path.write_bytes(("synthetic fixture " + name).encode("ascii"))
            files["profile"].write_bytes(protocol.canonical(raw))
            files["config"].write_bytes(protocol.canonical(config))
            provenance = {
                "format": "trollm.genie-profile-provenance.v1",
                "runtime": {"qairtVersion": "2.42.0.251225", "backend": "QnnHtp"},
                "device": {"manufacturer": "test", "model": "test", "soc": "test",
                           "firmware": "test", "androidSdk": 35, "abi": "arm64-v8a"},
                "model": {"name": "test", "revision": "test", "precision": "test"},
                "run": {"loadState": "unknown", "captureTimestampUtc": "2026-01-01T00:00:00Z"},
                "sha256": {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in files.items()},
            }
            observed = genie_profile.import_profile(provenance, files)
            self.assertEqual(observed["observed"]["metrics"], metrics)
            self.assertEqual(observed["observed"]["boundary"], "GenieDialog_query")
            self.assertEqual(observed["contextTokens"], 2048)

            files["profile"].write_bytes(b"change")
            with self.assertRaisesRegex(protocol.EvidenceError, "profile.*digest"):
                genie_profile.import_profile(provenance, files)
            files["profile"].write_bytes(protocol.canonical(raw))

            config["dialog"]["engine"]["backend"]["type"] = "QnnGpu"
            files["config"].write_bytes(protocol.canonical(config))
            provenance["sha256"]["config"] = hashlib.sha256(files["config"].read_bytes()).hexdigest()
            with self.assertRaisesRegex(protocol.EvidenceError, "HTP text dialog"):
                genie_profile.import_profile(provenance, files)

    def test_rejects_profile_without_generation_or_with_multiple_queries(self):
        raw = {"header": {"header_version": {}, "version": {}, "artifact_type": "example"},
               "metadata": {"timestamp": 1}, "components": [{"name": "dialog", "type": "dialog", "events": []}]}
        with self.assertRaises(protocol.EvidenceError):
            genie_profile.parse_genie(raw)
        query = {"type": "GenieDialog_query", "duration": 3, "start": 2, "stop": 5}
        raw["components"][0]["events"] = [query, query]
        with self.assertRaisesRegex(protocol.EvidenceError, "single text query"):
            genie_profile.parse_genie(raw)


if __name__ == "__main__":
    unittest.main()
