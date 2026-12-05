import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

if __package__:
    from . import qualcomm
else:
    import qualcomm


def group(**fields):
    return {
        "component": "Test model", "device": "Test phone", "runtime": "engine",
        "precision": "quant", "tool_versions": {"engine": "1.0"},
        "llm_metrics": [{"context_length": 256, "desired_compute_unit": "cpu",
                         "prefill_tokens_per_second": 14.5, "tokens_per_second": 5}],
        **fields,
    }


def scorecard(*groups):
    return yaml.safe_dump({"performance_metrics": list(groups)}).encode("utf-8")


class QualcommImportTest(unittest.TestCase):
    def cli(self, raw, *args):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scorecard.yaml"
            path.write_bytes(raw)
            return subprocess.run(
                [sys.executable, qualcomm.__file__, str(path), "--revision", "v1.0.0", *args],
                capture_output=True, check=False,
            )

    def test_offline_cli_emits_only_observed_token_rates_and_catalog_dimensions(self):
        handset = "Téléphone A"
        raw = scorecard(
            group(device=handset),
            group(device=handset, runtime="other", tool_versions=None, llm_metrics=[
                {"prefill_tokens_per_second": 0, "tokens_per_second": None,
                 "file_size": 1200, "temperature": 0.2, "time_to_first_token_range_milliseconds": [3, 8]},
            ]),
            group(device="Other phone"),
            {"device": handset, "inference_time_us": 500},
        )
        sha = hashlib.sha256(raw).hexdigest()
        output = self.cli(raw, "--device", handset, "--expect-sha256", sha)
        self.assertEqual(output.returncode, 0, output.stderr.decode())
        records = [json.loads(line) for line in output.stdout.decode("utf-8").splitlines()]
        self.assertEqual(len(records), 2)
        self.assertEqual(output.stdout, self.cli(raw, "--device", handset).stdout)
        all_records = list(qualcomm.import_scorecard(raw, "v1.0.0"))
        self.assertEqual(records, [r for r in all_records if r["data"]["device"] == handset])
        for row in records:
            self.assertEqual(set(row), {"format", "id", "axis", "source", "data"})
            self.assertEqual(row["format"], "trollm.evidence.v1")
            self.assertRegex(row["id"], r"^qualcomm-[0-9a-f]{64}$")
            self.assertEqual(row["axis"], "deviceFitness")
            self.assertEqual(row["source"], {"kind": "vendorReference", "name": "Qualcomm AI Hub Models",
                                             "sha256": sha, "revision": "v1.0.0"})
        self.assertEqual(records[0]["data"], {
            "model": "Test model", "device": handset, "runtime": "engine", "precision": "quant",
            "requestedCompute": "cpu", "contextTokens": 256, "toolVersions": {"engine": "1.0"},
            "metrics": {"prefillTokensPerSecond": 14.5, "generationTokensPerSecond": 5},
        })
        self.assertEqual(records[1]["data"], {
            "model": "Test model", "device": handset, "runtime": "other", "precision": "quant",
            "requestedCompute": None, "contextTokens": None, "toolVersions": {},
            "metrics": {"prefillTokensPerSecond": 0},
        })

    def test_identity_includes_config_and_source_and_coalesces_repeated_records(self):
        metrics = group()["llm_metrics"][0]
        variants = [group(), group(runtime="other"), group(precision="other"), group(component="other"),
                    group(device="other"), group(tool_versions={"engine": "2.0"}),
                    group(llm_metrics=[metrics | {"context_length": 512}]),
                    group(llm_metrics=[metrics | {"desired_compute_unit": "npu"}])]
        raw = scorecard(*variants, group(), group())
        ids = {row["id"] for row in qualcomm.import_scorecard(raw, "v1.0.0")}
        self.assertEqual(len(ids), len(variants))
        for changed, revision in [(raw, "a" * 40), (raw, "refs/tags/another-release"), (raw + b"\n", "v1.0.0")]:
            self.assertTrue(ids.isdisjoint(row["id"] for row in qualcomm.import_scorecard(changed, revision)))

    def test_digest_mismatch_and_conflicting_configurations_never_emit_partial_output(self):
        item = group()["llm_metrics"][0]
        conflicting = group(llm_metrics=[item, item | {"tokens_per_second": 7}])
        for raw, args, message in [
            (scorecard(group()), ["--expect-sha256", "0" * 64], "SHA-256"),
            (scorecard(group(), conflicting), [], "conflicting"),
            (scorecard(group()), ["--device", "unknown"], "no matching"),
        ]:
            with self.subTest(message=message):
                run = self.cli(raw, *args)
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(run.stdout, b"")
                self.assertIn(message, run.stderr.decode())

    def test_rejects_ambiguous_or_invalid_numeric_fields(self):
        cases = [
            {"tokens_per_second": -1}, {"tokens_per_second": False}, {"tokens_per_second": "7"},
            {"prefill_tokens_per_second": float("nan")}, {"tokens_per_second": float("inf")},
            {"context_length": 0, "tokens_per_second": 2},
            {"context_length": True, "tokens_per_second": 2},
            {"desired_compute_unit": ["cpu"], "tokens_per_second": 2},
            {"time_to_first_token_range_milliseconds": [3, 8]},
        ]
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(qualcomm.ScorecardError):
                qualcomm.import_scorecard(scorecard(group(llm_metrics=[fields])), "v1.0.0")
        with self.assertRaises(qualcomm.ScorecardError):
            qualcomm.import_scorecard(scorecard(group(tool_versions={"engine": 2.50})), "v1.0.0")

    def test_input_bounds_and_duplicate_yaml_keys(self):
        for raw in [
            b"performance_metrics: []\nperformance_metrics: []\n",
            b"performance_metrics: " + b"[" * 100 + b"]" * 100,
            b" " * (qualcomm.MAX_BYTES + 1),
            b"performance_metrics: !!python/name:os.system ''",
            b"performance_metrics: \xff",
        ]:
            with self.subTest(header=raw[:25]), self.assertRaises(qualcomm.ScorecardError):
                qualcomm.import_scorecard(raw, "v1.0.0")
        measurement = {"tokens_per_second": 2}
        raw = scorecard(group(llm_metrics=[measurement] * (qualcomm.MAX_CONFIGURATIONS + 1)))
        with self.assertRaisesRegex(qualcomm.ScorecardError, "too many"):
            qualcomm.import_scorecard(raw, "v1.0.0")
        with self.assertRaisesRegex(qualcomm.ScorecardError, "release tag"):
            qualcomm.import_scorecard(scorecard(group()), "main")


if __name__ == "__main__":
    unittest.main()
