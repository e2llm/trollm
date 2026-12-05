import builtins
import hashlib
import io
import importlib.util
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import protocol, providers
else:
    import protocol
    import providers


ROOT = Path(__file__).resolve().parent


def proof(name):
    with patch.object(sys, "path", [str(ROOT / "providers"), *sys.path]):
        return runpy.run_path(str(ROOT / "providers" / name))


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.digest = "ab" * 32
        self.pack = {"id": "synthetic-labels", "cases": [
            {"id": "choose", "scenario": "supported", "query": "Name the colour", "reference": "Blue", "rubric": "exact-text"},
            {"id": "abstain", "scenario": "missing", "query": "Name the missing mark", "reference": "ASK", "rubric": "exact-text"},
        ]}
        self.records = []
        for n, (candidate, case, outcome, response) in enumerate([
                ("a", "choose", "response", "Blue"), ("a", "abstain", "timeout", None),
                ("b", "choose", "response", "blue"), ("b", "abstain", "response", ""),
                ("c", "choose", "error", None)]):
            data = {"outcome": outcome}
            if response is not None:
                data["response"] = response
            self.records.append({"id": f"ev-{n}", "axis": "semanticQuality", "source": {"kind": "fixture", "name": "private-source"},
                                 "trial": {"id": f"trial-{n}", "caseId": case, "casePackSha256": self.digest, "candidate": candidate},
                                 "data": data})
        self.records.append({"axis": "executionIntegrity", "private": "unselected"})
        self.records[0]["trial"]["settingsSha256"] = "a1" * 32

    def test_projection_preserves_attempts_and_exact_matching(self):
        mlflow = providers.project("mlflow", self.pack, self.digest, self.records)
        foundry = providers.project("foundry", self.pack, self.digest, self.records)
        self.assertEqual(mlflow["candidates"], foundry["candidates"])
        self.assertEqual([r["correct"] for r in foundry["candidates"]], [1, 0, 0])
        self.assertEqual([r["correct_per_answer"] for r in foundry["candidates"]], [1, 0, None])
        self.assertEqual([r["correct_per_attempt"] for r in foundry["candidates"]], [.5, 0, 0])
        self.assertEqual(foundry["candidates"][2]["cases_without_semantic_outcome"], 1)
        self.assertEqual(len(foundry["coverage"]), 5)
        items = [entry["item"] for entry in foundry["create_run"]["data_source"]["source"]["content"]]
        self.assertEqual(len(items), 3)
        self.assertEqual({item["trial_id"] for item in items}, {"trial-0", "trial-2", "trial-3"})
        self.assertEqual({item["case_pack_sha256"] for item in items}, {self.digest})
        self.assertEqual([i["response"] for i in items if i["trial_id"] == "trial-3"], [""])
        self.assertEqual([i["settings_sha256"] for i in items if i["trial_id"] == "trial-0"], ["a1" * 32])
        first_digest = hashlib.sha256(protocol.canonical(self.records[0])).hexdigest()
        self.assertEqual(next(i["evidence_sha256"] for i in items if i["trial_id"] == "trial-0"), first_digest)
        self.assertEqual(next(i["evidence_sha256"] for i in foundry["coverage"] if i["outcome"] == "timeout"),
                         hashlib.sha256(protocol.canonical(self.records[1])).hexdigest())
        for item in items:
            expected = next(r for r in mlflow["rows"] if r["evidence_id"] == item["evidence_id"])
            self.assertEqual(item, {k: v for k, v in expected.items() if k != "local_exact_score"})
        for row in mlflow["rows"]:
            self.assertEqual("response" in row, row["outcome"] == "response")
            self.assertEqual("local_exact_score" in row, row["outcome"] == "response")
        for document in (mlflow, foundry):
            self.assertNotIn("private-source", json.dumps(document))
            self.assertNotIn("unselected", json.dumps(document))

    def test_all_missing_outcomes_have_no_cloud_run(self):
        doc = providers.project("foundry", self.pack, self.digest, self.records[4:])
        self.assertIsNone(doc["create_run"])
        self.assertEqual(doc["coverage"][0]["outcome"], "error")
        self.assertEqual(doc["candidates"][0]["attempted"], 1)

    def test_provenance_and_trials_with_only_other_evidence(self):
        original = providers.project("foundry", self.pack, self.digest, self.records)
        self.records[0]["source"].update({"revision": "revised", "sha256": "f2" * 32})
        self.records[0]["event"] = {"stream": "main", "seq": 3}
        self.records.append({"id": "fitness", "axis": "deviceFitness", "trial": {
            "id": "c-abstain", "caseId": "abstain", "casePackSha256": self.digest, "candidate": "c"},
            "source": {"kind": "fixture", "name": "fixture"}, "data": {"device": "private-device-label"}})
        foundry = providers.project("foundry", self.pack, self.digest, self.records)
        mlflow = providers.project("mlflow", self.pack, self.digest, self.records)
        def first_digest(doc):
            return next(r["evidence_sha256"] for r in doc["coverage"] if r["trial_id"] == "trial-0")
        self.assertNotEqual(first_digest(original), first_digest(foundry))
        self.assertEqual(foundry["trial_coverage"], mlflow["trial_coverage"])
        self.assertEqual(mlflow["trial_coverage"]["c"], {"observedTrials": 2, "withoutSemanticOutcome": 1, "unobservedCases": 0})
        self.assertEqual(mlflow["candidates"][2]["cases_without_semantic_outcome"], 1)
        self.assertNotIn("private-device-label", json.dumps(foundry))

    @unittest.skipUnless(importlib.util.find_spec("openai"), "optional OpenAI Evals client not installed")
    def test_official_evals_request_models_and_transport(self):
        check = proof("foundry_check.py")["check"]
        pack_path = ROOT / "examples" / "cases.json"
        pack, digest = protocol.load_pack(pack_path)
        records = protocol.load_records(ROOT / "examples" / "observations.jsonl", pack, digest)
        doc = providers.project("foundry", pack, digest, records)
        result = check(doc)
        self.assertEqual((result["requests_checked"], result["attempts"], result["answered"]), (2, 8, 6))
        doc["create_run"]["data_source"]["source"]["content"].pop()
        with self.assertRaisesRegex(ValueError, "differs from"):
            check(doc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.jsonl"
            errors = [r for r in records if r["axis"] == "semanticQuality" and r["data"]["outcome"] == "error"]
            path.write_text("".join(json.dumps(r) + "\n" for r in errors))
            doc = providers.project("foundry", pack, digest, errors)
            result = check(doc, pack_path, path)
            self.assertEqual((result["requests_checked"], result["attempts"], result["answered"]), (1, 1, 0))

    def test_network_proof_accepts_only_complete_enrolled_projection(self):
        pack, digest = protocol.load_pack(ROOT / "examples" / "cases.json")
        records = protocol.load_records(ROOT / "examples" / "observations.jsonl", pack, digest)
        original = providers.project("mlflow", pack, digest, records)
        mlflow = proof("mlflow_check.py")
        self.assertEqual(mlflow["canonical_digest"](original), mlflow["SYNTHETIC_SHA256"])
        changed = [{**original, "extra": "private-payload"},
                   {**original, "rows": [{**original["rows"][0], "private": "private-payload"}, *original["rows"][1:]]},
                   {**original, "rows": [{**original["rows"][0], "ground_truth": "changed"}, *original["rows"][1:]]},
                   {**original, "case_pack_sha256": self.digest}, {**original, "rows": []}]
        raw = [json.dumps(item).encode() for item in changed]
        raw += [b'{"rows":[],"rows":[]}', b" " * (65536 + 1), b"[]", b"{broken"]
        original_import = builtins.__import__

        def reject_mlflow(name, *args, **kwargs):
            if name == "mlflow":
                self.fail("input reached MLflow before preflight")
            return original_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory, patch.object(builtins, "__import__", reject_mlflow):
            path = Path(directory) / "private-path.json"
            with patch.dict(os.environ, {"MLFLOW_TRACKING_URI": "https://unused.invalid", "MLFLOW_WORKSPACE": "synthetic"}):
                for data in raw:
                    path.write_bytes(data)
                    with self.assertRaises(ValueError):
                        mlflow["check"](path, "synthetic")
                path.write_text(json.dumps(original))
                with self.assertRaisesRegex(ValueError, "workspace"):
                    mlflow["check"](path, "other-project")
                with patch.dict(os.environ, {"MLFLOW_TRACKING_URI": "https://name:private@unused.invalid"}):
                    with self.assertRaisesRegex(ValueError, "embedded credentials"):
                        mlflow["check"](path, "synthetic")

    def test_tracking_proof_disables_sdk_usage_reporting_before_import(self):
        pack, digest = protocol.load_pack(ROOT / "examples" / "cases.json")
        records = protocol.load_records(ROOT / "examples" / "observations.jsonl", pack, digest)
        original = providers.project("mlflow", pack, digest, records)
        checker = proof("mlflow_check.py")
        original_import = builtins.__import__
        seen = []

        def intercept(name, *args, **kwargs):
            if name == "mlflow" or name == "mlflow.entities":
                seen.append(os.environ.get("MLFLOW_DISABLE_TELEMETRY"))
                raise ImportError("reached MLflow import")
            return original_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "projection.json"
            path.write_text(json.dumps(original))
            with patch.dict(os.environ, {"MLFLOW_TRACKING_URI": "https://tracking.example.invalid",
                                         "MLFLOW_WORKSPACE": "synthetic", "MLFLOW_DISABLE_TELEMETRY": "false"}), \
                    patch.object(builtins, "__import__", intercept):
                with self.assertRaisesRegex(ImportError, "reached MLflow import"):
                    checker["check"](path, "synthetic")
                os.environ["MLFLOW_DISABLE_TELEMETRY"] = "false"
                with self.assertRaisesRegex(ImportError, "reached MLflow import"):
                    checker["log_missing"](None, "synthetic", [])
        self.assertEqual(seen, ["true", "true"])

    def test_provider_cli_errors_hide_inputs_and_private_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "private-input-path"
            path.write_text('{"private-payload":true}')
            for command in ([ROOT / "providers.py", "mlflow", path, path],
                            [ROOT / "providers" / "mlflow_check.py", path, "--workspace", "synthetic"],
                            [ROOT / "providers" / "foundry_check.py", path]):
                result = subprocess.run([sys.executable, *command], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(result.stdout)
                self.assertNotIn("private-", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_output_budget_includes_repeated_case_bytes_before_writing(self):
        self.pack["cases"][0]["query"] = 'é"\n' * 1500
        records = [self.records[0], {**self.records[0], "id": "ev-repeat", "trial": {
            **self.records[0]["trial"], "id": "repeat", "repeat": 2}}]
        for provider in ("foundry", "mlflow"):
            first = providers.project(provider, self.pack, self.digest, records[:1])
            size = 1 + sum(len(chunk.encode()) for chunk in providers.ENCODER.iterencode(first))
            with patch.object(providers, "MAX_PROJECTION_BYTES", size), \
                    patch.object(providers.protocol, "load_pack", return_value=(self.pack, self.digest)), \
                    patch.object(providers.protocol, "load_records", return_value=records), \
                    patch.object(sys, "argv", ["providers", provider, "pack", "evidence"]), \
                    patch.object(sys, "stdout", new_callable=io.StringIO) as output, \
                    patch.object(sys, "stderr", new_callable=io.StringIO) as errors:
                self.assertEqual(providers.project(provider, self.pack, self.digest, records[:1]), first)
                with self.assertRaises(SystemExit):
                    providers.main()
                self.assertEqual(output.getvalue(), "")
                self.assertIn("byte limit", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
