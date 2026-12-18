import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

import hardware_profile as hw
import protocol


def point(offset, value):
    return {"offsetMs": offset, "value": value}


def span(a, b):
    return {"first": point(100, a), "last": point(400, b)}


def checkpoint():
    slot = hashlib.sha256(b"reasoner").hexdigest()
    doc = {
        "format": hw.CHECKPOINT, "nativeRuntime": "trollm-uniffi", "level": "receipts",
        "runId": "d25d4677-1c69-42f3-a4bf-e9812f5cdf7a", "workerId": "90063c17-ec9e-4553-8732-be25b99891c0",
        "flowSha256": "1" * 64, "installationSha256": "2" * 64, "workerState": "succeeded",
        "resumedWorker": False, "workerElapsedMs": 500, "omittedDeviceSamples": 0, "omittedReceipts": 0,
        "device": {"manufacturer":"Fixture","model":"Test","socManufacturer":"Fixture","socModel":"Fixture",
                   "abi":"arm64-v8a","firmwareBuild":"private firmware detail","androidSdk":35,
                   "applicationId":"com.trollm.app.diagnostic","apkSha256":"3"*64,"revision":"1"*40},
        "models": [{"slotSha256":slot,"modelSha256":"5"*64,"engine":"llamaCpp","contextTokens":512,
                    "temperature":0.1,"topP":0.95}],
        "modelCalls": [{"seq":4,"eventSha256":"7"*64,"slotSha256":slot,"failed":False,"finishReason":"stop",
                        "tokensIn":12,"tokensOut":2,"ms":50,"diagnostics":{"prefillMs":0,"generationMs":10,
                        "settings":{"engine":"llama.cpp","backend":None}},"modelIo":{"firstSampledTokenMs":6}}],
        "deviceSampling":{"nominalIntervalMs":1000}, "contentCalls":0, "omittedContentCalls":0,
        "deviceSamples":[{"offsetMs":o,"thermalStatus":t,"processPssKiB":p}
                         for o,t,p in [(100,0,0),(250,3,1200),(400,2,900)]],
    }
    doc["hardwareProfile"] = {
        "format":hw.FORMAT,"sampleCount":3,"firstOffsetMs":100,"lastOffsetMs":400,
        "processCpuTimeMs":dict(span(200,650),deltaMs=450),"processPeakRssKiB":point(400,9000),
        "systemMemory":{"totalBytes":span(50000,50000),"availableBytes":span(24000,18000),
                        "minAvailableBytes":point(250,16000),"lowMemoryObserved":False},
        "thermalStatus":dict(span(0,2),max=point(250,3)),
        "battery":{"charging":dict(span(False,True),observedSamples=3,changedWhileObserved=True),
                   "plugged":dict(span(False,False),observedSamples=3,changedWhileObserved=True),
                   "chargeCounterMicroampereHours":span(1000,1001),"energyCounterNanowattHours":span(2**54,0)},
        "inventory":{"supportedAbis":["arm64-v8a"],"cpuFeatures":["neon","dotprod"],"advertisedGlesVersion":196610,
                     "compiledRuntimes":["llama-cpp","bitnet-i2s"]},
    }
    return doc


class WorkerHardwareTest(unittest.TestCase):
    def test_optional_sensor_readings_preserve_poll_offsets_and_signed_values(self):
        doc = checkpoint()
        samples = doc["deviceSamples"]
        samples[0]["sensors"] = {"batteryTemperatureDeciC": -12, "batteryVoltageMillivolts": 3850,
                                 "batteryCurrentMicroamperes": -175000, "thermalHeadroom": 0.25}
        samples[2]["sensors"] = {"batteryCurrentMicroamperes": 0, "thermalHeadroom": 1.125}
        report = hw.inspect(doc, "a" * 64)
        self.assertEqual(report["sampling"]["sensorReadings"],
                         [{"offsetMs": r["offsetMs"], **r["sensors"]} for r in (samples[0], samples[2])])
        metrics = hw.mlflow_metrics(doc)
        for key, value in (("whole_battery_temperature_deci_c_min", -12),
                           ("whole_battery_voltage_mv_samples", 1), ("whole_battery_current_ua_min", -175000),
                           ("whole_battery_current_ua_max", 0), ("whole_battery_current_ua_max_offset_ms", 400),
                           ("android_thermal_headroom_samples", 2), ("android_thermal_headroom_min", 0.25),
                           ("android_thermal_headroom_max", 1.125)):
            self.assertEqual(metrics[key], value)
        self.assertNotIn("sensorReadings", hw.inspect(checkpoint(), "a" * 64)["sampling"])
        samples[2]["sensors"]["thermalHeadroom"] = 2**54
        metrics = hw.mlflow_metrics(doc)
        self.assertNotIn("android_thermal_headroom_max", metrics)
        self.assertNotIn("android_thermal_headroom_max_offset_ms", metrics)

    def test_sensor_extension_refuses_invalid_numbers_and_unrelated_data(self):
        invalid = ({}, {"label": "private"}, {"batteryCurrentMicroamperes": -(2**31)},
                   {"batteryTemperatureDeciC": True}, {"batteryVoltageMillivolts": 0},
                   {"thermalHeadroom": float("nan")}, {"thermalHeadroom": -0.25}, {"thermalHeadroom": "0.1"})
        for value in invalid:
            doc = checkpoint()
            doc["deviceSamples"][0]["sensors"] = value
            with self.subTest(value=value), self.assertRaises(protocol.EvidenceError):
                hw.mlflow_metrics(doc)

    def test_real_windows_units_and_reported_engine_have_separate_scopes(self):
        doc = checkpoint()
        schema = json.loads((protocol.ROOT / "schemas/android-hardware-profile.v1.schema.json").read_bytes())
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(doc["hardwareProfile"])
        self.assertEqual(hw.checked_profile(doc), doc["hardwareProfile"])
        metrics = hw.mlflow_metrics(doc)
        self.assertEqual(metrics["app_process_cpu_ms_observed_delta"], 450)
        self.assertEqual(metrics["app_process_lifetime_peak_rss_kib"], 9000)
        self.assertEqual(metrics["system_min_sampled_available_bytes_offset_ms"], 250)
        self.assertEqual(metrics["android_thermal_status_observed_max"], 3)
        self.assertEqual(metrics["system_low_memory_observed"], 0)
        self.assertEqual(metrics["whole_battery_plugged_changed_while_observed"], 1)
        self.assertEqual(metrics["whole_battery_remaining_nwh_last"], 0)
        self.assertNotIn("whole_battery_remaining_nwh_first", metrics)
        self.assertNotIn("whole_battery_remaining_nwh_first_offset_ms", metrics)
        report = hw.inspect(doc, "f" * 64)
        self.assertEqual(report["models"][0]["reportedBackendCounts"], {"unreported":1})
        self.assertEqual(report["models"][0]["configuredTemperature"], 0.1)
        self.assertEqual(report["models"][0]["configuredTopP"], 0.95)
        self.assertEqual(report["models"][0]["measurements"]["prefillMs"]["p50"], 0)
        self.assertEqual(report["sampling"]["sampledProcessPssKiB"]["max"], 1200)
        self.assertNotIn("firmwareBuild", report["device"])

    def test_worker_schema_admits_ordinary_legacy_and_receipt_only_model_checks(self):
        schemas = protocol.ROOT / "schemas"
        registry = Registry().with_resources(
            (name, Resource.from_contents(json.loads((schemas / name).read_bytes()))) for name in (
                "android-hardware-profile.v1.schema.json", "android-model-check.v1.schema.json",
                "model-call-capture.v1.schema.json",
            )
        )
        schema = json.loads((schemas / "android-diagnostic.v1.schema.json").read_bytes())
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, registry=registry)
        ordinary = checkpoint()
        validator.validate(ordinary)
        signals = ordinary["deviceSamples"][0]
        signals["sensors"] = {"batteryCurrentMicroamperes": 0, "thermalHeadroom": 1.125}
        ordinary["modelCalls"][0]["diagnostics"]["traceCallId"] = "a" * 32
        validator.validate(ordinary)
        signals["sensors"]["batteryVoltageMillivolts"] = 0
        self.assertFalse(validator.is_valid(ordinary))
        del signals["sensors"]
        ordinary["modelCalls"][0]["diagnostics"]["traceCallId"] = "A" * 32
        self.assertFalse(validator.is_valid(ordinary))
        del ordinary["modelCalls"][0]["diagnostics"]["traceCallId"]
        ordinary.pop("hardwareProfile")
        validator.validate(ordinary)
        # Historical build metadata is a private worker checkpoint sibling,
        # not a newly exported v1 evidence field.
        self.assertFalse(validator.is_valid(ordinary | {"buildIdentity": {"format": "trollm.android-build-identity.v1"}}))
        native = json.loads((Path(__file__).parent / "fixtures/android-model-check-stub-v1.json").read_bytes())
        validator.validate(native)
        for extra in ({"casePackSha256": "a" * 64, "evaluationCaseIds": ["a"]},
                      {"level": "content"}, {"hardwareProfile": None}):
            with self.subTest(extra=extra):
                self.assertFalse(validator.is_valid(native | extra))

    def test_known_application_ids_are_valid_in_schema_and_hardware_report(self):
        schema_path = protocol.ROOT / "schemas/android-diagnostic.v1.schema.json"
        schema = json.loads(schema_path.read_bytes())
        validator = Draft202012Validator(schema["properties"]["device"])
        doc = checkpoint()
        for package in ("com.trollm.app", "com.trollm.app.preview", "com.trollm.app.diagnostic",
                        "com.trollm.app.diagnostic.trial", "com.trollm.app.diagnostic.rc"):
            with self.subTest(package=package):
                doc["device"]["applicationId"] = package
                validator.validate(doc["device"])
                self.assertEqual(hw.inspect(doc, "9" * 64)["device"]["apkSha256"],
                                 doc["device"]["apkSha256"])
        doc["device"]["applicationId"] = "com.trollm.app.diagnostic.rc.other"
        self.assertFalse(validator.is_valid(doc["device"]))
        with self.assertRaisesRegex(protocol.EvidenceError, "Invalid diagnostic device"):
            hw.inspect(doc, "9" * 64)

    def test_legacy_capture_does_not_acquire_new_measurements_or_replies(self):
        doc = checkpoint()
        doc.pop("hardwareProfile")
        doc.update(content={"private":"SECRET-TEST"}, journals={"sentinel":"private journal"})
        self.assertEqual(hw.mlflow_metrics(doc), {})
        report = hw.inspect(doc, "e" * 64)
        self.assertIsNone(report["hardwareProfile"])
        self.assertEqual(report["sampling"]["observedThermalFirstMaxLast"], [0,3,2])
        self.assertEqual(report["models"][0]["finishCounts"], {"stop":1})
        self.assertNotIn("SECRET-TEST", json.dumps(report))
        self.assertNotIn("private journal", json.dumps(report))
        self.assertNotIn("energyJoules", json.dumps(report))
        doc["deviceSamples"] = []
        self.assertIsNone(hw.inspect(doc, "e" * 64)["sampling"]["sampledProcessPssKiB"])

    def test_refuses_contradictory_anchors_counters_or_arbitrary_inventory(self):
        changes = [
            ("count", lambda h: h.update(sampleCount=2)),
            ("bad delta", lambda h: h["processCpuTimeMs"].update(deltaMs=300)),
            ("no observed offset", lambda h: h["processPeakRssKiB"].update(offsetMs=395)),
            ("reversed time", lambda h: h["battery"]["charging"]["first"].update(offsetMs=400)
                               or h["battery"]["charging"]["last"].update(offsetMs=100)),
            ("thermal", lambda h: h["thermalStatus"]["max"].update(value=4)),
            ("omitted thermal", lambda h: h.pop("thermalStatus")),
            ("minimum", lambda h: h["systemMemory"]["minAvailableBytes"].update(value=18001)),
            ("sentinel", lambda h: h["battery"]["chargeCounterMicroampereHours"]["last"].update(value=-(2**31))),
            ("integer as bool", lambda h: h["battery"]["plugged"]["last"].update(value=1)),
            ("missing coverage", lambda h: h["battery"]["plugged"].pop("observedSamples")),
            ("incomplete reversal", lambda h: h["battery"]["plugged"].update(observedSamples=2)),
            ("unobserved flip", lambda h: h["battery"]["charging"].update(changedWhileObserved=False)),
            ("untrusted inventory", lambda h: h["inventory"].update(serial="private data")),
            ("duplicate features", lambda h: h["inventory"].update(cpuFeatures=["neon","neon"])),
        ]
        for name, change in changes:
            doc = checkpoint()
            change(doc["hardwareProfile"])
            with self.subTest(name=name), self.assertRaises(protocol.EvidenceError):
                hw.checked_profile(doc)

    def test_failures_missing_phases_and_report_only_members_remain_explicit(self):
        doc = checkpoint()
        second = copy.deepcopy(doc["modelCalls"][0])
        second.update(seq=9, eventSha256="8"*64, failed=True, finishReason=None, diagnostics={}, modelIo={},
                      ms=12, tokensIn=None, tokensOut=None)
        doc["modelCalls"].append(second)
        model = hw.inspect(doc, "c"*64)["models"][0]
        self.assertEqual(model["finishCounts"], {"stop":1,"native-error":1})
        self.assertEqual(model["measurements"]["executorCallMs"]["count"], 2)
        self.assertEqual(model["measurements"]["generationMs"]["count"], 1)
        self.assertEqual(model["reportedEngineCounts"], {"llama.cpp":1,"unreported":1})
        doc["hardwareProfile"] = None
        with self.assertRaises(protocol.EvidenceError):
            hw.inspect(doc, "c"*64)

    def test_cli_writes_new_private_content_free_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, out = root / "worker.json", root / "observation.json"
            src.write_bytes(protocol.canonical(checkpoint()) + b"\n")
            cmd = [sys.executable, str(Path(hw.__file__)), str(src), "--output", str(out)]
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            prior = out.read_bytes()
            self.assertEqual(json.loads(prior)["checkpointSha256"], hashlib.sha256(src.read_bytes()).hexdigest())
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertEqual(out.read_bytes(), prior)
