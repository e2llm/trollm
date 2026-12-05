"""Exercise the comparison gate with scripted checkpoints and synthetic Android readings."""

import json
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import compare_model_checks as comparison
import model_check
from test_model_check import checkpoint, normal


def worker(index, delivery=(20, 25, 30), fit=(35, 40, 45)):
    """Give the Rust stub fixture synthetic BitNet timing and hardware observations."""
    value = checkpoint()
    value.update(runId=f"aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaa{index}",
                 workerId=f"bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbb{index}",
                 workerElapsedMs=4200)
    value["device"].update(abi="arm64-v8a", socManufacturer="test", socModel="example",
                           firmwareBuild="private firmware text")
    value["models"][0].update(temperature=index / 10, engine="bitnet", modelSha256=model_check.BITNET_DIGEST)
    offsets = (100, 1100, 2100, 3100, 4100)
    value["deviceSamples"] = [{"offsetMs": ms, "processPssKiB": None, "thermalStatus": 0}
                              for ms in offsets]
    first_thermal, last_thermal = ({"offsetMs": ms, "value": 0} for ms in (offsets[0], offsets[-1]))
    first_power, last_power = ({"offsetMs": ms, "value": False} for ms in (offsets[0], offsets[-1]))
    value["hardwareProfile"] = {
        "format": "trollm.android-hardware-profile.v1",
        "sampleCount": len(offsets), "firstOffsetMs": offsets[0], "lastOffsetMs": offsets[-1],
        "thermalStatus": {"first": first_thermal, "max": first_thermal, "last": last_thermal},
        "battery": {name: {"first": dict(first_power), "last": dict(last_power),
                            "observedSamples": len(offsets), "changedWhileObserved": False}
                    for name in ("charging", "plugged")},
    }
    check, calls = value["modelCheck"], value["modelCalls"]
    check["modelSizeBytes"] = 1_187_801_280
    call_times = (100, *[ms for group in zip(delivery, fit) for ms in group])
    for i, (call, trial, ms) in enumerate(zip(calls, check["trials"], call_times)):
        normal(call, trial, ms)
        call["eventSha256"] = model_check.digest(f"{index}:{i}".encode())
        call["tokensOut"] = 3 + index
        call["capacity"] = {"contextTokens": 3072, "contextRemaining": 3072 - call["tokensIn"],
                            "effectiveMaxTokens": 32}
        timing = call["diagnostics"]
        timing.update(totalMs=ms, prepareMs=1 + ms // 10)
        timing["settings"].update(engine="bitnet-i2s", backend="cpu", configuredThreads=4,
                                  configuredBatchThreads=4, batchTokens=2048, microBatchTokens=512)
        call["modelIo"]["firstSampledTokenMs"] = timing["prepareMs"] + timing["prefillMs"] + 1
        trial["phase"] = "retained-model" if i else "first-worker-call"
    calls[0]["diagnostics"].update(loadMs=50, weightVerifyMs=120, preparationWaitMs=0, preparationAsync=True)
    check["loadReceiptSeq"] = calls[0]["seq"]
    refresh_projection(value)
    return value


def refresh_projection(value):
    check = value["modelCheck"]
    trials = check["trials"]
    check["outcomes"] = {outcome: sum(trial["outcome"] == outcome for trial in trials)
                         for outcome in model_check.OUTCOMES}
    calls = {call["seq"]: call for call in value["modelCalls"]}
    for case in comparison.CASES:
        rows = [calls[trial["receiptSeq"]] for trial in trials
                if trial["case"] == case and trial["phase"] == "retained-model"
                and trial["outcome"] in comparison.NORMAL]
        times = [row["diagnostics"] for row in rows]
        check["retainedByCase"][case] = {
            "successfulCalls": len(rows),
            "callMs": model_check.spread(rows, "ms"),
            "prefillMs": model_check.spread(times, "prefillMs"),
            "decodeMs": model_check.spread(times, "generationMs"),
        }


class CompareModelChecksTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.left, self.right = (Path(directory.name) / name for name in ("left.json", "right.json"))

    def save(self, left, right):
        for path, value in zip((self.left, self.right), (left, right)):
            path.write_text(json.dumps(value), encoding="utf-8")

    def compare(self, left, right, *, same=True):
        self.save(left, right)
        return comparison.compare(self.left, self.right, same_physical_device=same)

    def test_candidate_carries_proven_latency_work_and_first_load(self):
        left = worker(1)
        right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
        report = self.compare(left, right)
        self.assertEqual(report["decision"]["kind"], "candidate-for-representative-retest")
        self.assertEqual(report["decision"]["side"], "left")
        self.assertEqual(report["configurationDifferences"], ["temperature"])
        self.assertEqual(report["nativeSettingDifferences"], [])
        self.assertEqual(report["rightMinusLeftMedianRetainedCallMs"], {"delivery": 16.0, "fit": 20.0})
        self.assertEqual(report["left"]["expectedTrials"], 7)
        self.assertEqual(report["left"]["outcomes"]["exact"], 7)
        self.assertEqual(report["left"]["conditions"]["thermal"]["status"], "constant-at-samples")
        observed = report["left"]["retainedByCase"]["delivery"]["measurements"]
        self.assertEqual(observed["callMs"], {"n": 3, "median": 25, "min": 20, "max": 30, "range": 10})
        self.assertEqual(observed["executorTotalMs"], observed["callMs"])
        self.assertEqual(observed["tokensOut"]["median"], 4)
        self.assertEqual(report["right"]["retainedByCase"]["delivery"]["measurements"]["tokensOut"]["median"], 5)
        self.assertEqual(report["left"]["firstRecordedLoad"]["measurements"]["loadMs"], 50)
        self.assertEqual(report["left"]["firstRecordedLoad"]["measurements"]["weightVerifyMs"], 120)
        self.assertIs(report["left"]["firstRecordedLoad"]["preparationAsync"], True)
        self.assertEqual(report["left"]["firstRecordedLoad"]["trial"], "initial")
        self.assertEqual(report["left"]["checkpointSha256"], model_check.digest(self.left.read_bytes()))
        self.assertEqual(report["left"]["runIdSha256"], model_check.digest(left["runId"].encode()))
        reverse = self.compare(right, left)["decision"]
        self.assertEqual(reverse["kind"], "candidate-for-representative-retest")
        self.assertEqual(reverse["side"], "right")
        encoded = json.dumps(report)
        for private in (left["runId"], left["workerId"], "private firmware text", "Choose option B.",
                        left["modelCalls"][0]["modelIo"]["response"]["sha256"]):
            self.assertNotIn(private, encoded)

    def test_ties_split_and_identical_config_have_no_preference(self):
        left = worker(1)
        slower = ((37, 41, 55), (50, 60, 70))
        faster = ((10, 15, 20), (20, 25, 30))
        for delivery, fit in (((20, 25, 30), slower[1]), (faster[0], slower[1])):
            result = self.compare(left, worker(2, delivery, fit))
            self.assertEqual(result["decision"]["kind"], "no-preference")
            self.assertIn("both questions", result["decision"]["reasons"][0])
        right = worker(2, *slower)
        right["models"] = left["models"]
        result = self.compare(left, right)
        self.assertEqual(result["configurationDifferences"], [])
        self.assertEqual(result["decision"]["kind"], "no-preference")

    def test_missing_timeout_and_insufficient_retained_evidence(self):
        right = worker(2)
        missing = right["modelCalls"].pop()
        self.assertEqual(right["modelCheck"]["trials"][-1]["receiptSeq"], missing["seq"])
        right["modelCheck"]["trials"][-1].update(receiptSeq=None, outcome="missing", phase="unknown")
        right["modelCalls"][-1].update(finishReason="timeout", trialOutcome="timeout")
        right["modelCheck"]["trials"][-2]["outcome"] = "timeout"
        refresh_projection(right)
        result = self.compare(worker(1), right)
        self.assertEqual(result["decision"]["kind"], "no-preference")
        row = result["right"]
        self.assertEqual(row["expectedTrials"], 7)
        self.assertEqual(row["outcomes"]["missing"], 1)
        self.assertEqual(row["outcomes"]["timeout"], 1)
        self.assertEqual(row["retainedByCase"]["fit"]["measurements"]["callMs"]["n"], 2)
        self.assertEqual(row["retainedByCase"]["delivery"]["measurements"]["callMs"]["n"], 2)

    def test_scripted_fixture_never_supplies_retained_timings(self):
        left = checkpoint()
        left["device"].update(worker(2)["device"])
        result = self.compare(left, worker(2))
        self.assertEqual(result["decision"]["kind"], "no-preference")
        self.assertEqual(result["left"]["outcomes"]["unverified"], 7)
        self.assertIsNone(result["left"]["retainedByCase"]["delivery"]["measurements"]["callMs"])

    def test_unknown_and_mixed_conditions_withhold_preference(self):
        for field in ("thermal", "charging", "plugged", "coverage"):
            with self.subTest(field=field):
                right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
                if field == "thermal":
                    right["deviceSamples"][2]["thermalStatus"] = 1
                    right["hardwareProfile"]["thermalStatus"]["max"] = {"value": 1, "offsetMs": 2100}
                elif field == "coverage":
                    right["omittedDeviceSamples"] = 3
                else:
                    entry = right["hardwareProfile"]["battery"][field]
                    entry["last"]["value"] = entry["changedWhileObserved"] = True
                result = self.compare(worker(1), right)
                self.assertEqual(result["decision"]["kind"], "no-preference")
                self.assertEqual(result["right"]["conditions"][field]
                                 if field == "coverage" else result["right"]["conditions"][field]["status"],
                                 "incomplete" if field == "coverage" else "mixed")
        right = worker(2)
        del right["hardwareProfile"]["battery"]["charging"]
        result = self.compare(worker(1), right)
        self.assertEqual(result["right"]["conditions"]["charging"]["status"], "unknown")
        self.assertEqual(result["decision"]["kind"], "no-preference")

    def test_matching_sustained_power_and_complete_thermal_are_required(self):
        right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
        power = right["hardwareProfile"]["battery"]
        for entry in power.values():
            entry["first"]["value"] = entry["last"]["value"] = True
        result = self.compare(worker(1), right)
        self.assertEqual(result["right"]["conditions"]["charging"]["status"], "constant-at-samples")
        self.assertEqual(result["decision"]["kind"], "no-preference")

        right["deviceSamples"][2]["thermalStatus"] = None
        result = self.compare(worker(1), right)
        self.assertEqual(result["right"]["conditions"]["thermal"]["status"], "unknown")
        self.assertEqual(result["decision"]["kind"], "no-preference")

    def test_same_power_endpoints_can_hide_changes_or_missing_observations(self):
        for flags, status in (({"changedWhileObserved": True}, "mixed"),
                              ({"observedSamples": 4}, "matching-endpoints"),
                              ({}, "matching-endpoints")):
            with self.subTest(flags=flags):
                right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
                entry = right["hardwareProfile"]["battery"]["charging"]
                if flags:
                    entry.update(flags)
                else:
                    del entry["observedSamples"], entry["changedWhileObserved"]
                result = self.compare(worker(1), right)
                self.assertEqual(result["right"]["conditions"]["charging"]["status"], status)
                self.assertEqual(result["decision"]["kind"], "no-preference")

    def test_sampling_cadence_is_pinned_and_sparse_coverage_stays_incomplete(self):
        right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
        right["deviceSamples"] = right["deviceSamples"][::4]
        profile = right["hardwareProfile"]
        profile["sampleCount"] = 2
        for entry in profile["battery"].values():
            entry["observedSamples"] = 2
        result = self.compare(worker(1), right)
        self.assertEqual(result["right"]["conditions"]["coverage"], "incomplete")
        self.assertEqual(result["decision"]["kind"], "no-preference")
        right["deviceSampling"]["nominalIntervalMs"] = 10_000
        with self.assertRaisesRegex(ValueError, "Invalid hardware sampling metadata"):
            self.compare(worker(1), right)

    def test_cross_worker_thread_and_batch_differences_are_reported_and_block_preference(self):
        for setting, value in (("configuredThreads", 16), ("configuredBatchThreads", 16),
                               ("batchTokens", 1024), ("microBatchTokens", 256), ("batchTokens", None)):
            with self.subTest(setting=setting, value=value):
                right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
                for call in right["modelCalls"]:
                    call["diagnostics"]["settings"][setting] = value
                result = self.compare(worker(1), right)
                self.assertEqual(result["configurationDifferences"], ["temperature"])
                self.assertEqual(result["nativeSettingDifferences"], [setting])
                self.assertEqual(result["right"]["retainedNativeSettings"][0][setting], value)
                self.assertEqual(result["decision"]["kind"], "no-preference")

    def test_llama_cpp_without_backend_telemetry_has_no_preference(self):
        right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
        _, _, _, pinned_model = model_check.canonical()
        right["models"][0].update(engine="llamaCpp", modelSha256=pinned_model["sha256"])
        right["modelCheck"]["modelSizeBytes"] = pinned_model["sizeBytes"]
        for call in right["modelCalls"]:
            call["diagnostics"]["settings"].update(engine="llama.cpp", backend=None)
        result = self.compare(worker(1), right)
        self.assertEqual(result["right"]["outcomes"]["exact"], 7)
        self.assertEqual(result["nativeSettingDifferences"], ["engine", "backend"])
        self.assertEqual(result["decision"]["kind"], "no-preference")
        right["modelCalls"][-1]["diagnostics"]["settings"]["backend"] = "cpu"
        with self.assertRaisesRegex(ValueError, "Invalid recorded native configuration"):
            self.compare(worker(1), right)

    def test_shortened_request_or_undocumented_backend_has_no_preference(self):
        for setting in ("maxTokens", "backend"):
            with self.subTest(setting=setting):
                right = worker(2, delivery=(37, 41, 55), fit=(50, 60, 70))
                if setting == "maxTokens":
                    right["modelCalls"][-1]["modelIo"]["maxTokens"] = 31
                    right["modelCalls"][-1]["capacity"]["effectiveMaxTokens"] = 31
                else:
                    right["modelCalls"][-1]["diagnostics"]["settings"]["backend"] = None
                result = self.compare(worker(1), right)
                self.assertEqual(result["decision"]["kind"], "no-preference")

    def test_pairs_require_the_same_known_diagnostic_application(self):
        left, right = worker(1), worker(2)
        for application_id in ("com.trollm.app.diagnostic", "com.trollm.app.diagnostic.trial",
                               "com.trollm.app.diagnostic.rc"):
            with self.subTest(application_id=application_id):
                left["device"]["applicationId"] = right["device"]["applicationId"] = application_id
                self.compare(left, right)
        left["device"]["applicationId"] = "com.trollm.app.diagnostic"
        with self.assertRaisesRegex(ValueError, "profile differs"):
            self.compare(left, right)
        right["device"]["applicationId"] = "com.trollm.app.diagnostic.rc.other"
        with self.assertRaisesRegex(ValueError, "Incomplete diagnostic APK"):
            self.compare(left, right)

    def test_mixed_device_or_forged_evidence_is_rejected(self):
        changes = (
            (lambda right: right["device"].update(apkSha256="c" * 64), "profile differs"),
            (lambda right: right["device"].update(androidSdk=34), "profile differs"),
            (lambda right: right["device"].update(firmwareBuild="other"), "profile differs"),
            (lambda right: right["device"].update(socModel="other"), "profile differs"),
            (lambda right: right["device"].update(socModel=""), "Incomplete"),
            (lambda right: right.update(resumedWorker=True), "Resumed"),
            (lambda right: right.update(runId="bad"), "Invalid diagnostic run or worker identity"),
            (lambda right: right.update(flowSha256="c" * 64), "workload provenance"),
            (lambda right: right["modelCheck"].update(archiveSha256="c" * 64), "projection differs"),
            (lambda right: right["modelCalls"][-1]["diagnostics"].update(generationMs=30_000), "projection differs"),
            (lambda right: right["modelCalls"][-1]["modelIo"].update(firstSampledTokenMs=30_000), "worker interval"),
            (lambda right: right["modelCalls"][-1]["modelIo"].update(firstSampledTokenMs=1000), "call interval"),
            (lambda right: right["modelCalls"][-1]["modelIo"].update(firstSampledTokenMs=44), "native generation phases"),
            (lambda right: right["modelCalls"][-1]["diagnostics"].update(prepareMs=40), "call interval"),
            (lambda right: right["modelCalls"][-1]["diagnostics"].update(totalMs=46), "total differs"),
            (lambda right: right["modelCalls"][-1]["diagnostics"]["settings"].update(configuredThreads=2**31),
             "Invalid recorded native configuration"),
            (lambda right: right["modelCalls"][-1]["diagnostics"]["settings"].update(batchTokens=128),
             "Invalid recorded native configuration"),
            (lambda right: right["modelCheck"]["trials"][-1].update(outcome="different"), "projection differs"),
        )
        for change, message in changes:
            with self.subTest(change=change):
                right = worker(2)
                change(right)
                with self.assertRaisesRegex(ValueError, message):
                    self.compare(worker(1), right)

    def test_reused_file_worker_run_and_original_receipts_are_rejected(self):
        left, right = worker(1), worker(2)
        self.save(left, right)
        with self.assertRaisesRegex(ValueError, "different checkpoint"):
            comparison.compare(self.left, self.left, same_physical_device=True)
        with self.assertRaisesRegex(ValueError, "different checkpoint"):
            self.compare(left, left)
        with self.assertRaisesRegex(ValueError, "same physical"):
            self.compare(left, right, same=False)
        for key in ("runId", "workerId"):
            right = worker(2)
            right[key] = left[key]
            with self.assertRaisesRegex(ValueError, "distinct runs and workers"):
                self.compare(left, right)
        right = worker(2)
        right["modelCalls"][0]["eventSha256"] = left["modelCalls"][0]["eventSha256"]
        with self.assertRaisesRegex(ValueError, "reuse original"):
            self.compare(left, right)

    def test_cli_writes_new_private_output(self):
        self.save(worker(1), worker(2))
        command = [sys.executable, str(Path(comparison.__file__)), str(self.left), str(self.right)]
        result = subprocess.run(command, capture_output=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        command.append("--same-physical-device")
        result = subprocess.run(command, capture_output=True, check=True)
        report = json.loads(result.stdout)
        destination = self.left.with_name("comparison.json")
        command.extend(["--output", str(destination)])
        result = subprocess.run(command, capture_output=True, check=True)
        self.assertFalse(result.stdout)
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
        self.assertEqual(json.loads(destination.read_bytes()), report)
        result = subprocess.run(command, capture_output=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(destination.read_bytes()), report)


if __name__ == "__main__":
    unittest.main()
