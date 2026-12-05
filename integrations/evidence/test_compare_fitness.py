import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

import android_trials
import candidate
import compare_fitness as report
import protocol
from replay import compare


def sha(value):
    return report.digest(protocol.canonical(value))


class PairedMeasurements(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pack = {"format": protocol.PACK, "id": "fixture", "cases": [
            {"id": key, "scenario": key, "query": "Choose " + key, "reference": key, "rubric": "exact-text"}
            for key in ("one", "two")]}
        self.pin = sha(self.pack)
        self.sides = ["base", "other"]

    def host(self):
        root = self.root / "replay"
        source = {"kind": "verified-native-application-requests", "journalSha256": "f" * 64, "flowSha256": "e" * 64}
        models, entries, trials = {}, [], []
        for side, name in enumerate(self.sides):
            runtime = "llama.cpp"
            settings = dict(contextTokens=256, temperature=0.0, topP=1.0, watchdogSeconds=15, seed=42, probeSha256="d" * 64)
            pins = dict(modelSha256=str(side) * 64, settingsSha256=sha(settings), runtimeRevision="fixture-v1")
            models[name] = dict(modelBytes=24, weightVerifyMs=5, settings=settings, **pins)
            for index, case in enumerate(self.pack["cases"], 1):
                seq = 2 * index
                grammar = None if index == 1 else 'root ::= "test"'
                stops = [] if index == 1 else ["!"]
                req = dict(prompt=case["query"], grammarGbnf=grammar, stop=stops, maxTokens=12,
                           maxDuration=dict(secs=10, nanos=0))
                trial = dict(caseId=case["id"], casePackSha256=self.pin, candidate=name,
                             repeat=1, flowSha256=source["flowSha256"], **pins)
                trial["id"] = "replay-" + sha(dict(trial, journalSha256=source["journalSha256"],
                                                   eventSeq=seq, requestSha256=sha(req)))
                finish = "timeout" if name == "base" and index == 2 else "stop"
                answer = "partial" if finish == "timeout" else case["reference"]
                receipt = dict(id=trial["id"], caseId=case["id"], candidate=name, eventSeq=seq, requestSha256=sha(req),
                               finish=finish, wallMs=index * 10, maxTokens=req["maxTokens"], maxDuration=req["maxDuration"],
                               grammarSha256=report.digest(grammar.encode()) if grammar else None,
                               stopSha256=[report.digest(s.encode()) for s in stops],
                               responseUtf8Bytes=len(answer), responseSha256=report.digest(answer.encode()))
                trials.append(receipt)
                measured = dict(modelBytes=24, executorCallMs=index + side, firstSampledTokenMs=0)
                data = dict(finish=finish, response=answer, runtime=runtime, metrics=measured)
                origin = dict(kind="host", name="native fixture", revision=pins["runtimeRevision"], sha256=source["journalSha256"])
                entries.extend(compare.observations(data, trial, origin, seq, settings))
        proof = dict(format="trollm.host-replay.v1", casePackSha256=self.pin, repeat=1, source=source, candidates=models,
                     host={"system": "Linux", "architecture": "fixture", "logicalCpusInAffinity": 2},
                     driverSha256="c" * 64, trials=trials)
        compare.write_results(root, entries, proof, [])
        return root

    def measured(self, path, expected=None):
        return report.host_block(path, self.pack, self.pin, self.sides, expected)

    def test_native_measured_zeros_failure_denominators_and_no_static_sample_multiplication(self):
        result = report.summarize(self.pack, self.pin, [self.measured(self.host())])
        self.assertEqual(result["semanticQuality"]["paired"]["wins"], 1)
        m = result["deviceFitness"]["executorCallMs"]
        self.assertEqual((m["allMatched"]["pairs"], m["bothStopped"]["pairs"]), (2, 1))
        self.assertEqual(m["allMatched"]["candidateMinusBaseline"], {"p50": 1, "p90": 1})
        self.assertIsNone(result["deviceFitness"]["firstSampledTokenMs"]["allMatched"]["changeOfP50Percent"])
        self.assertNotIn("modelBytes", result["deviceFitness"])
        self.assertEqual(result["configurations"]["baseline"]["modelBytes"], 24)

    def test_native_file_binding_and_legacy_associations(self):
        root = self.host()
        proof = json.loads((root / "proof.json").read_bytes())
        observations = root / "observations.jsonl"
        actual = report.digest(observations.read_bytes())
        self.assertEqual(proof["observationsSha256"], actual)
        observations.write_bytes(observations.read_bytes() + b"\n")
        with self.assertRaisesRegex(protocol.EvidenceError, "Observation bytes"):
            self.measured(root)
        del proof["observationsSha256"]
        (root / "proof.json").write_bytes(protocol.canonical(proof))
        legacy = self.measured(root)
        self.assertEqual(legacy.sources["association"], "legacy-trial-ids")
        self.assertNotIn("probeWallMs", report.summarize(self.pack, self.pin, [legacy])["deviceFitness"])
        pins = (sha(proof), report.digest(observations.read_bytes()))
        self.assertIn("probeWallMs", report.summarize(self.pack, self.pin, [self.measured(root, pins)])["deviceFitness"])
        with self.assertRaisesRegex(protocol.EvidenceError, "supplied pins"):
            self.measured(root, (pins[0], actual))
        with self.assertRaisesRegex(protocol.EvidenceError, "more than once"):
            report.summarize(self.pack, self.pin, [legacy, self.measured(root)])

    def test_native_source_kind_agrees_with_the_reported_digest_field(self):
        root = self.host()
        proof = json.loads((root / "proof.json").read_bytes())
        proof["source"]["kind"] = "verified-android-worker-projections"
        (root / "proof.json").write_bytes(protocol.canonical(proof))
        with self.assertRaisesRegex(protocol.EvidenceError, "kind and digest"):
            self.measured(root)

    def test_nonempty_grammar_and_stop_receipts_keep_ordered_bounds_in_pair(self):
        root = self.host()
        proof = json.loads((root / "proof.json").read_bytes())
        proof["trials"][-1]["stopSha256"].append("b" * 64)
        (root / "proof.json").write_bytes(protocol.canonical(proof))
        with self.assertRaisesRegex(protocol.EvidenceError, "Effective requests differ"):
            report.summarize(self.pack, self.pin, [self.measured(root)])

    def phone(self, name):
        from test_android_handoff import AndroidHandoff
        fixture = AndroidHandoff()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        raw = b"GGUF-synthetic-model-" + name.encode()
        fixture.weights.write_bytes(raw)
        model_pin = report.digest(raw)
        fixture.model.update(sizeBytes=len(raw), sha256=model_pin, url="urn:sha256:" + model_pin)
        fixture.args.model = fixture.write("model.json", fixture.model)
        fixture.doc["models"][0]["modelSha256"] = model_pin
        fixture.checked_candidate()
        candidate.create(fixture.args)
        doc = fixture.doc
        doc.update(runId=str(uuid.uuid4()), workerId=str(uuid.uuid4()), workerState="succeeded",
                   workerElapsedMs=1500, resumedWorker=False, level="receipts")
        doc.pop("content")
        doc["device"].update(abi="arm64-v8a", socManufacturer="fixture", socModel="test", firmwareBuild="test-build",
                             applicationId="com.trollm.app.diagnostic")
        fixture.call["diagnostics"] = {"settings": dict(configuredThreads=2, configuredBatchThreads=2,
            configuredContextTokens=512, batchTokens=64, microBatchTokens=32, engine="llama.cpp", backend="cpu")}
        return fixture.args.output, doc

    def phone_block(self, base, other, platform="fixture", vary="model"):
        for name, item in (("baseline",base),("candidate",other)):
            (self.root / name).write_bytes(protocol.canonical(item[1]))
        pack, pin, blocks = report.android_blocks(base[0], other[0], [[self.root / "baseline"]], [[self.root / "candidate"]],
                                                 platform, "unknown", vary)
        return report.summarize(pack, pin, blocks)

    def test_receipts_only_answers_and_worker_memory_preserve_scope(self):
        base, other = self.phone("first"), self.phone("second")
        other[1]["modelCalls"][0]["modelIo"]["response"]["sha256"] = "3" * 64
        result = self.phone_block(base, other)
        self.assertEqual(result["semanticQuality"]["paired"]["losses"], 1)
        self.assertEqual(result["deviceFitness"]["executorCallMs"]["bothStopped"]["pairs"], 1)
        self.assertNotIn("peakPssBytes", result["deviceFitness"])
        self.assertEqual(result["blockEvidence"][0]["workers"]["baseline"]["intervals"][0]["sampledPeakPssBytes"], 12 * 1024)
        self.assertFalse(result["environment"]["archiveBudgetVerified"])
        other[1]["modelCalls"][0]["diagnostics"]["settings"]["configuredThreads"] = 4
        result = self.phone_block(base, other)
        self.assertEqual(result["timingScopes"], {"different-execution-settings": 1})
        self.assertEqual(result["deviceFitness"]["executorCallMs"]["allMatched"]["pairs"], 0)
        self.assertEqual(result["semanticQuality"]["paired"]["losses"], 1)

    def test_optional_worker_hardware_stays_with_the_observed_interval(self):
        from test_hardware_profile import checkpoint
        base, other = self.phone("first"), self.phone("second")
        hardware = checkpoint()
        hardware["deviceSamples"][1]["sensors"] = {"batteryTemperatureDeciC": 304, "thermalHeadroom": 0.125}
        base[1].update(deviceSamples=hardware["deviceSamples"], hardwareProfile=hardware["hardwareProfile"])
        result = self.phone_block(base, other)
        workers = result["blockEvidence"][0]["workers"]
        self.assertEqual(workers["baseline"]["intervals"][0]["hardwareProfile"]["processCpuTimeMs"]["deltaMs"], 450)
        self.assertNotIn("hardwareProfile", workers["candidate"]["intervals"][0])
        self.assertEqual(workers["baseline"]["intervals"][0]["sensorReadings"],
                         [{"offsetMs": 250, "batteryTemperatureDeciC": 304, "thermalHeadroom": 0.125}])
        self.assertNotIn("sensorReadings", workers["candidate"]["intervals"][0])
        self.assertNotIn("processCpuTimeMs", result["deviceFitness"])

    def test_attributed_zero_call_worker_remains_missing_without_making_a_receipt_envelope(self):
        base, other = self.phone("first"), self.phone("second")
        other[1].update(modelCalls=[], deviceSamples=[], workerState="failed")
        result = self.phone_block(base, other)
        self.assertEqual(result["semanticQuality"]["candidate"]["missingCaseBlocks"], 1)
        self.assertIsNone(result["semanticQuality"]["candidate"]["percent"])
        self.assertEqual(result["pairedCaseBlocks"], 0)
        handoff = candidate.verified_handoff(other[0])
        with self.assertRaisesRegex(protocol.EvidenceError, "No candidate observations"):
            android_trials.project(handoff[0], handoff[1], [self.root / "candidate"], "other", 1, "fixture", handoff[2])

    def test_repeated_case_and_platform_do_not_create_an_extra_pair(self):
        base, other = self.phone("first"), self.phone("second")
        repeated = copy.deepcopy(other[1]["modelCalls"][0])
        repeated["seq"] += 1
        other[1]["modelCalls"].append(repeated)
        result = self.phone_block(base, other)
        self.assertEqual(result["semanticQuality"]["candidate"]["attempted"], 2)
        self.assertEqual(result["semanticQuality"]["candidate"]["repeatedCaseBlocks"], 1)
        self.assertEqual(result["pairedCaseBlocks"], 0)
        for item in (base, other):
            item[1]["device"].update(model="sdk_gphone64_x86_64", socModel="ranchu", abi="x86_64")
        with self.assertRaisesRegex(protocol.EvidenceError, "SDK emulator"):
            self.phone_block(base, other, "physical")

    def test_missing_response_cannot_be_a_completed_measurement_pair(self):
        base, other = self.phone("first"), self.phone("second")
        call = other[1]["modelCalls"][0]
        call.update(failed=True, trialOutcome="error")
        call["modelIo"]["response"] = {"sha256": None,"utf8Bytes": None}
        result = self.phone_block(base, other)
        self.assertEqual(result["deviceFitness"]["executorCallMs"]["bothStopped"]["pairs"], 0)
        self.assertEqual(result["semanticQuality"]["candidate"]["outcomeCounts"], {"error": 1})

    def test_unmeasured_controls_and_different_preparation_keep_semantics(self):
        base, other = self.phone("first"), self.phone("second")
        data = base[1]["modelCalls"][0]["diagnostics"]
        del data["settings"]["batchTokens"]
        report1 = self.phone_block(base, other)
        self.assertEqual(report1["timingScopes"], {"unmeasured-execution-settings": 1})
        self.assertEqual(report1["semanticQuality"]["paired"]["ties"], 1)
        data["settings"]["batchTokens"] = 64
        data["preparationAsync"] = True
        report2 = self.phone_block(base, other)
        self.assertEqual(report2["timingScopes"], {"different-preparation-observations": 1})

    def test_observed_archive_budget_is_worker_bound(self):
        baseline, original = self.phone("first")
        updated = copy.deepcopy(original)
        updated.update(runId=str(uuid.uuid4()), workerId=str(uuid.uuid4()))
        def evidence(doc, name, budget):
            checkpoint = self.root / (name + "-checkpoint.json")
            checkpoint.write_bytes(protocol.canonical(doc))
            manifest = {k: doc[k] for k in ("runId", "workerId", "flowSha256", "installationSha256",
                                             "workerState", "level", "casePackSha256", "models")}
            manifest.update(format=report.segments.FORMAT, budget=budget, streams={"receipts": {
                "firstSequenceExclusive": 0, "lastObservedSeq": 5, "bytes": 0, "omitted": 1,
                "quotaBytes": report.segments.BUDGETS[budget]["receipts"], "parts": [],
            }})
            path = self.root / (name + "-manifest.json")
            path.write_bytes(protocol.canonical(manifest))
            return [checkpoint, path]
        a = evidence(original, "old", "compact")
        b = evidence(updated, "new", "extended")
        pack, pin, blocks = report.android_blocks(baseline, baseline, [a], [b], "fixture", "unknown", "capture")
        summary = report.summarize(pack, pin, blocks)
        self.assertEqual(summary["environment"]["archiveBudgets"], ["compact", "extended"])
        self.assertTrue(summary["environment"]["archiveBudgetVerified"])
        bad = json.loads(a[1].read_bytes())
        bad["installationSha256"] = "c" * 64
        a[1].write_bytes(protocol.canonical(bad))
        with self.assertRaisesRegex(protocol.EvidenceError, "different worker or model"):
            report.android_blocks(baseline, baseline, [a], [b], "fixture", "unknown", "capture")

    def test_capture_comparison_requires_same_install_and_distinct_observed_policies(self):
        base = self.phone("first")
        other = (base[0], copy.deepcopy(base[1]))
        other[1].update(runId=str(uuid.uuid4()), workerId=str(uuid.uuid4()), level="content")
        result = self.phone_block(base, other, vary="capture")
        self.assertEqual(result["environment"]["captureLevels"], ["receipts", "content"])
        other[1]["level"] = "receipts"
        with self.assertRaisesRegex(protocol.EvidenceError, "Capture policies"):
            self.phone_block(base, other, vary="capture")
        other[1]["level"] = "content"
        other[1]["runId"] = base[1]["runId"]
        with self.assertRaisesRegex(protocol.EvidenceError, "more than once"):
            self.phone_block(base, other, vary="capture")

    def device_pair(self):
        first, second = self.phone("fixed"), self.phone("fixed")
        second[1]["device"].update(model="Board B", socModel="chip B", firmwareBuild="second-board-build")
        for _, doc in (first, second):
            for call in doc["modelCalls"]:
                call["eventSha256"] = sha([doc["runId"], call["seq"]])
                call["diagnostics"]["settings"]["backend"] = None
        return first, second

    def test_device_cli_pairs_equal_work_and_retains_both_profiles(self):
        first, second = self.device_pair()
        second[1]["modelCalls"][0]["ms"] = 4
        for name, (_, doc) in zip(("board-a.json", "board-b.json"), (first, second)):
            (self.root / name).write_bytes(protocol.canonical(doc))
        output = self.root / "comparison.json"
        subprocess.run([sys.executable, report.__file__, "android", "--vary", "device", "--platform", "fixture",
                        "--baseline-handoff", first[0], "--candidate-handoff", first[0],
                        "--baseline-run", self.root / "board-a.json", "--candidate-run", self.root / "board-b.json",
                        "--output", output], check=True, capture_output=True)
        data = json.loads(output.read_bytes())
        environment = data["environment"]
        self.assertEqual(environment["operatorDeclaredPlatform"], "fixture")
        self.assertEqual(environment["deviceProfiles"]["candidate"]["model"], "Board B")
        profiles = environment["deviceProfiles"]
        self.assertNotEqual(profiles["baseline"]["reportedDeviceProfileSha256"],
                            profiles["candidate"]["reportedDeviceProfileSha256"])
        self.assertNotIn("second-board-build", output.read_text())
        self.assertNotIn("Choose one.", output.read_text())
        self.assertEqual(data["configurations"]["baseline"], data["configurations"]["candidate"])
        subset = data["deviceFitness"]["executorCallMs"]["bothExactSameTokens"]
        self.assertEqual((subset["pairs"], subset["changeOfP50Percent"]), (1, -20))

    def test_device_timing_subset_requires_exact_stops_and_observed_equal_token_work(self):
        first, second = self.device_pair()
        call = second[1]["modelCalls"][0]
        for change in ({"tokensOut": 2}, {"tokensIn": None}, {"tokensIn": 0, "tokensOut": 0}):
            saved = call.copy()
            call.update(change)
            with self.subTest(change=change):
                measured = self.phone_block(first, second, vary="device")["deviceFitness"]["executorCallMs"]
                self.assertEqual(measured["bothStopped"]["pairs"], 1)
                self.assertEqual(measured["bothExactSameTokens"]["pairs"], 0)
            call.update(saved)
        call["modelIo"]["response"]["sha256"] = "3" * 64
        data = self.phone_block(first, second, vary="device")
        self.assertEqual(data["semanticQuality"]["paired"]["losses"], 1)
        self.assertEqual(data["deviceFitness"]["executorCallMs"]["bothExactSameTokens"]["pairs"], 0)
        first[1]["modelCalls"][0].update(tokensIn=0, tokensOut=0)
        call.update(tokensIn=0, tokensOut=0)
        call["modelIo"]["response"] = first[1]["modelCalls"][0]["modelIo"]["response"]
        measured = self.phone_block(first, second, vary="device")["deviceFitness"]["executorCallMs"]
        self.assertEqual(measured["bothExactSameTokens"]["pairs"], 0)

    def test_device_coverage_retains_omissions_and_rejects_a_missing_case_label(self):
        first, second = self.device_pair()
        second[1]["omittedReceipts"] = 1
        result = self.phone_block(first, second, vary="device")
        self.assertEqual(result["timingScopes"], {"incomplete-case-receipts": 1})
        self.assertEqual(result["semanticQuality"]["candidate"]["attempted"], 1)
        self.assertEqual(result["deviceFitness"]["executorCallMs"]["bothExactSameTokens"]["pairs"], 0)
        second[1]["omittedReceipts"] = 0
        second[1]["workerState"] = "running"
        self.assertEqual(self.phone_block(first, second, vary="device")["timingScopes"], {"incomplete-case-receipts": 1})
        second[1]["workerState"] = "succeeded"
        second[1]["resumedWorker"] = True
        self.assertEqual(self.phone_block(first, second, vary="device")["timingScopes"], {"incomplete-case-receipts": 1})
        second[1]["resumedWorker"] = False
        missing = copy.deepcopy(second[1]["modelCalls"][0])
        del missing["caseId"]
        missing["seq"] += 1
        second[1]["modelCalls"].append(missing)
        with self.assertRaisesRegex(protocol.EvidenceError, "lacks its case identity"):
            self.phone_block(first, second, vary="device")

    def test_device_detects_contradictory_journal_timing_counts_and_native_settings(self):
        first, second = self.device_pair()
        doc = second[1]
        call = doc["modelCalls"][0]
        call["diagnostics"].update(traceCallId="a" * 32, tracePreparationId="b" * 32)
        pack, _, handoff, _ = candidate.verified_handoff(second[0])
        task, _ = dict(candidate.case_requests(pack, handoff))[call["caseId"]]
        event = {key: copy.deepcopy(call[key]) for key in ("seq", "ms", "tokensIn", "tokensOut", "failed",
                 "finishReason", "modelIo", "grammarSha256", "requestPromptSha256", "requestPromptUtf8Bytes", "diagnostics")}
        event.update(type="model_call", taskRef=task, node=task, slot="reasoner", runId=doc["runId"])
        call["modelCallOrdinal"] = event["modelCallOrdinal"] = 1
        event["attemptContext"] = {"epoch": "test", "attempt": 1, "frameDepth": 1, "node": task, "plan": "plan"}
        event["modelIo"]["format"] = "trollm.model-io.v1"
        doc["journals"] = {"main": {"records": [{"originalSha256": call["eventSha256"], "event": event}]}}
        self.assertEqual(self.phone_block(first, second, vary="device")["pairedCaseBlocks"], 1)
        for obj, key, value in ((event, "ms", 100), (event, "tokensOut", 7),
                               (event["diagnostics"], "tracePreparationId", "f" * 32),
                               (event["diagnostics"], "traceCallId", "d" * 32),
                               (event["diagnostics"]["settings"], "configuredThreads", 8)):
            old = obj[key]
            obj[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(protocol.EvidenceError, "Journal measurements"):
                self.phone_block(first, second, vary="device")
            obj[key] = old
        doc.pop("journals")
        archived = {"main": [{"seq": event["seq"], "originalSha256": call["eventSha256"], "data": event}]}
        requests = dict(candidate.case_requests(pack, handoff))
        self.assertTrue(report.device_worker_coverage(doc, archived, requests)["caseReceiptsComplete"])
        for obj, key, value in ((event, "finishReason", "length"), (event["modelIo"]["response"], "sha256", "3" * 64)):
            old = obj[key]
            obj[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(protocol.EvidenceError, "Archived event and numerical receipt"):
                report.device_worker_coverage(doc, archived, requests)
            obj[key] = old

    def test_device_crosschecks_archived_receipts_and_counts_extra_observed_calls(self):
        _, (_, doc) = self.device_pair()
        call = doc["modelCalls"][0]
        saved = copy.deepcopy(call)
        archived = {"receipts": [{"seq": call["seq"], "data": saved}]}
        self.assertTrue(report.device_worker_coverage(doc, archived, {})["caseReceiptsComplete"])
        saved["ms"] = 99
        with self.assertRaisesRegex(protocol.EvidenceError, "Archived numerical receipt"):
            report.device_worker_coverage(doc, archived, {})
        archived["receipts"].append({"seq": saved["seq"] + 1, "data": saved})
        saved["ms"] = call["ms"]
        result = report.device_worker_coverage(doc, archived, {})
        self.assertEqual(result["caseCallsOutsideCheckpoint"], 1)
        self.assertFalse(result["caseReceiptsComplete"])

    def test_device_early_setup_failure_retains_worker_without_attributing_model_calls(self):
        first, second = self.device_pair()
        doc = second[1]
        doc.update(models=[], modelCalls=[], workerState="worker-error")
        result = self.phone_block(first, second, vary="device")
        self.assertFalse(result["blockEvidence"][0]["workers"]["candidate"]["intervals"][0]["modelSlotRecorded"])
        self.assertEqual(result["semanticQuality"]["candidate"]["missingCaseBlocks"], 1)
        self.assertIsNone(result["semanticQuality"]["candidate"]["percent"])
        self.assertEqual(result["deviceFitness"]["executorCallMs"]["bothExactSameTokens"]["pairs"], 0)
        doc["modelCalls"] = first[1]["modelCalls"]
        with self.assertRaisesRegex(protocol.EvidenceError, "model slot differs"):
            self.phone_block(first, second, vary="device")

    def test_device_requires_fixed_workload_and_distinct_independent_hardware_evidence(self):
        first, second = self.device_pair()
        with self.assertRaisesRegex(protocol.EvidenceError, "same installed candidate"):
            self.phone_block(self.phone("other-model"), second, vary="device")
        for changes, error in (
            ({"apkSha256": "f" * 64}, "same diagnostic APK"),
            ({"revision": "a" * 40}, "same diagnostic APK"),
            ({"model": "unknown", "socModel": "unknown"}, "handset or SoC identity"),
            ({"model": first[1]["device"]["model"], "socModel": first[1]["device"]["socModel"]}, "handset or SoC identity"),
            ({"model": "sdk_gphone64_x86_64", "socModel": "ranchu"}, "SDK emulator"),
        ):
            device = second[1]["device"]
            original = device.copy()
            device.update(changes)
            with self.subTest(changes=changes), self.assertRaisesRegex(protocol.EvidenceError, error):
                self.phone_block(first, second, platform="physical", vary="device")
            device.update(original)
        with self.assertRaisesRegex(protocol.EvidenceError, "Device, firmware"):
            report.android_profile_pair(first[1]["device"], second[1]["device"], "fixture", "capture")
        second[1]["level"] = "content"
        with self.assertRaisesRegex(protocol.EvidenceError, "Capture policies"):
            self.phone_block(first, second, vary="device")
        second[1]["level"] = "receipts"
        second[1]["modelCalls"][0]["eventSha256"] = first[1]["modelCalls"][0]["eventSha256"]
        with self.assertRaisesRegex(protocol.EvidenceError, "independent workers"):
            self.phone_block(first, second, vary="device")


if __name__ == "__main__":
    unittest.main()
