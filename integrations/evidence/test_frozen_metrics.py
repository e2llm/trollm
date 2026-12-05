"""Validate the numerical scope independently of replay and provider delivery."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import jsonschema

if __package__:
    from . import frozen_metrics as frozen
else:
    import frozen_metrics as frozen


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "apps/desktop/server/tests/fixtures/frozen-session-metrics-v1.json"
SCHEMA = ROOT / "schemas/frozen-session-metrics.v1.schema.json"


class FrozenMetricsTest(unittest.TestCase):
    def fixture(self):
        return frozen.protocol.document(FIXTURE.read_bytes())

    def test_synthetic_android_archive_preserves_each_outcome_and_scope(self):
        archive = self.fixture()
        schema = frozen.protocol.document(SCHEMA.read_bytes())
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.validate(archive, schema)
        tags, metrics = frozen.metrics_and_pins(archive)
        self.assertEqual(tags["trollm.execution_platform"], "android")
        self.assertEqual(tags["trollm.frozen_state"], "interrupted")
        self.assertEqual(metrics["frozen_planned_case_count"], 5)
        self.assertEqual(metrics["frozen_case_01_outcome_unsupported"], 1)
        self.assertEqual(metrics["frozen_case_02_assessment_withheld"], 1)
        self.assertEqual(metrics["frozen_case_02_first_sampled_token_ms"], 0)
        self.assertEqual(metrics["frozen_case_03_executor_call_ms"], 49)
        self.assertEqual(metrics["frozen_case_04_outcome_submission-unconfirmed"], 1)
        self.assertEqual(metrics["frozen_case_05_outcome_missing"], 1)
        self.assertNotIn("frozen_case_03_output_tokens", metrics)
        self.assertNotIn("frozen_worker_elapsed_ms", metrics)
        self.assertNotIn("frozen_case_01_executor_call_ms", metrics)
        self.assertNotIn("frozen_case_04_executor_call_ms", metrics)
        self.assertNotIn("frozen_case_05_executor_call_ms", metrics)
        self.assertEqual(metrics["frozen_worker_thermal_headroom_max"], 0.4)

    def test_rejects_malformed_or_contradictory_measurements(self):
        changes = {
            "duplicate case": lambda a: a["cases"][1].update(caseIdSha256=a["cases"][0]["caseIdSha256"]),
            "duplicate link": lambda a: a["cases"][1].update(sourceLinkSha256=a["cases"][0]["sourceLinkSha256"]),
            "duplicate index": lambda a: a["cases"][1].update(index=1),
            "float index": lambda a: a["cases"][1].update(index=2.0),
            "request text": lambda a: a["cases"][1].update(requestSha256="prompt text"),
            "native provenance": lambda a: a.update(modelSha256="f" * 64),
            "run UUID": lambda a: a.update(sessionIdSha256="c6c1b04b-4ea8-43e7-ac88-7604264eb0e8"),
            "main timing": lambda a: a["cases"][1]["metrics"].update(executorCallMs=None),
            "unexpected timings": lambda a: a["cases"][1]["metrics"].update(privateTiming=0),
            "float timing": lambda a: a["cases"][1]["metrics"].update(prefillMs=0.0),
            "boolean timing": lambda a: a["cases"][1]["metrics"].update(prefillMs=True),
            "phase overlap": lambda a: a["cases"][1]["metrics"].update(prefillMs=40),
            "out of window": lambda a: a["cases"][1]["metrics"].update(firstSampledTokenMs=140),
            "zero token first sample": lambda a: a["cases"][1]["metrics"].update(outputTokens=0),
            "zero input": lambda a: a["cases"][1]["metrics"].update(inputTokens=0),
            "bitnet context": lambda a: a["cases"][1]["metrics"].update(inputTokens=4090),
            "positive tokens for native error": lambda a: a["cases"][2]["metrics"].update(inputTokens=1),
            "fake pending measurements": lambda a: a["cases"][3]["metrics"].update(executorCallMs=0),
            "incorrect pending": lambda a: a["cases"][3].update(assessment="incorrect"),
            "discontinuous tail": lambda a: a["cases"][3].update(outcome="missing")
            or a["cases"][4].update(outcome="submission-unconfirmed"),
            "false cold call": lambda a: a["cases"][2].update(modelState="fresh-model"),
            "fake elapsed": lambda a: a.update(workerElapsedMs=0),
            "missing preparation": lambda a: a["preparation"].update(loadMs=None),
            "linux sampling": lambda a: a.update(executionPlatform="linux"),
            "hardware text": lambda a: a["hardware"].update(firmware="unknown"),
            "out-of-window process sample": lambda a: a["hardware"].update(processCpuLastOffsetMs=1801),
            "missing process sample coverage": lambda a: a["hardware"].pop("processPssSamples"),
            "missing charge counter endpoint": lambda a: a["hardware"].pop("batteryChargeCounterFirstUah"),
            "impossible energy sample count": lambda a: a["hardware"].update(batteryEnergyCounterEndpoints=2),
            "inexact energy counter": lambda a: a["hardware"].update(batteryEnergyCounterFirstNwh=2**53),
            "contradictory charging state": lambda a: a["hardware"].update(
                batteryChargingFirst=1, batteryChargingSamples=1
            ),
            "unobserved settings": lambda a: a["cases"][0].update(observedSettingsSha256="e" * 64),
            "wrong battery scale": lambda a: a["hardware"].update(batteryCurrentMaxUa=2**31),
            "impossible sensor bounds": lambda a: a["hardware"].update(batteryVoltageMinMv=4050),
            "incorrect sensor coverage": lambda a: a["hardware"].update(batteryTemperatureSamples=1),
            "missing headroom bound": lambda a: a["hardware"].pop("thermalHeadroomMin"),
            "non-finite thermal headroom": lambda a: a["hardware"].update(thermalHeadroomMax=float("inf")),
            "unrepresentable integer thermal reading": lambda a: a["hardware"].update(thermalHeadroomMax=2**53 + 1),
            "headroom single-sample range": lambda a: a["hardware"].update(thermalHeadroomSamples=1),
            "inexact large metric": lambda a: a["hardware"].update(processPeakRssKiB=2**53),
        }
        for name, change in changes.items():
            with self.subTest(name=name), self.assertRaises(frozen.protocol.EvidenceError):
                archive = self.fixture()
                change(archive)
                frozen.metrics_and_pins(archive)

    def test_refuses_duplicate_document_fields_and_cross_session_identities(self):
        fixture = FIXTURE.read_bytes()
        for original, repeated in (
            (b'"index":1', b'"index":1,"index":1'),
            (b'"thermalStatusMax":1', b'"thermalStatusMax":1,"thermalStatusMax":1'),
        ):
            self.assertIn(original, fixture)
            with self.assertRaises(frozen.protocol.EvidenceError):
                frozen.protocol.document(fixture.replace(original, repeated, 1))
        with TemporaryDirectory() as temporary:
            destination = Path(temporary) / "duplicate"
            first, second = self.fixture(), self.fixture()
            second["reportSha256"] = "a" * 64
            with self.assertRaises(frozen.protocol.EvidenceError):
                frozen.write_sessions(destination, [first, second])
            self.assertFalse(destination.exists())
