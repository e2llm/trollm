import json
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import build_dataset
from contract import TrainingError, encoded, fingerprint, load_dataset, sha
import make_fixture
import phone_evidence


class DatasetTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.inputs = self.root / "inputs"
        make_fixture.make(self.inputs)
        self.approval_file = self.inputs / "approval.json"
        self.approval = json.loads(self.approval_file.read_bytes())
        self.output = self.root / "output"

    def build(self):
        self.approval_file.write_bytes(encoded(self.approval))
        return build_dataset.build(self.approval_file, self.output)

    def test_deterministic_pinned_split_and_private_files(self):
        result = self.build()
        rows, digest = load_dataset(self.output)
        self.assertEqual(digest, result["manifestSha256"])
        self.assertEqual([len(rows[split]) for split in ("train", "test")], [18, 9])
        for key in ("runId", "scenario", "prompt"):
            self.assertTrue(set(row[key] for row in rows["train"]).isdisjoint(row[key] for row in rows["test"]))
        second = self.root / "repeat"
        self.assertEqual(build_dataset.build(self.approval_file, second), result)
        for path in sorted(self.output.iterdir()):
            self.assertEqual(path.read_bytes(), (second / path.name).read_bytes())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)
        with self.assertRaises(FileExistsError):
            self.build()

    def test_legacy_explicit_consent_preserves_split_and_manifest_compatibility(self):
        result = self.build()
        reference = self.approval["consent"]["reference"]
        self.approval.update(format="trollm.training-approval.v1",
                             consent={"localTraining": True, "reference": reference})
        legacy = self.root / "legacy"
        cli = self.cli("--approval", legacy)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        legacy_result = json.loads(cli.stdout)
        self.assertEqual(legacy_result["manifestSha256"],
                         "c82f3a3196a5ee8bbc6edc2173ee45f75c1e617b0d4978ca07fc1a3216755149")
        self.assertEqual(legacy_result["splits"], result["splits"])
        self.assertEqual(load_dataset(legacy)[0], load_dataset(self.output)[0])
        for name in ("train.jsonl", "test.jsonl"):
            self.assertEqual((legacy / name).read_bytes(), (self.output / name).read_bytes())
        self.approval["consent"]["localTraining"] = False
        denied = self.root / "legacy-denied"
        cli = self.cli("--approval", denied)
        self.assertEqual(cli.returncode, 1)
        self.assertIn("Explicit consent", cli.stderr)
        self.assertFalse(denied.exists())

    def test_current_format_requires_its_own_local_consent(self):
        self.assertEqual(self.approval["format"], "trollm.dataset-approval.v1")
        self.approval["consent"] = {"localTraining": True, "reference": "legacy field in current format"}
        with self.assertRaisesRegex(TrainingError, "Unexpected JSON fields"):
            self.build()
        self.approval["consent"] = {"datasetPreparation": True, "reference": "local approval", "share": True}
        with self.assertRaisesRegex(TrainingError, "Unexpected JSON fields"):
            self.build()
        self.assertFalse(self.output.exists())

    def cli(self, mode, output):
        self.approval_file.write_bytes(encoded(self.approval))
        return subprocess.run([sys.executable, str(Path(build_dataset.__file__).resolve()),
                               mode, str(self.approval_file), "--output", str(output)],
                              capture_output=True, text=True, timeout=10)

    def test_review_receipt_counts_explicit_exclusions_and_pins_exact_dataset(self):
        excluded_run, mixed_run = self.approval["runs"][:2]
        discarded = excluded_run["selections"].copy()
        excluded_run["selections"] = []
        excluded_run["exclusions"] = [{"caseId": case["caseId"], "reason": "privacy"} for case in discarded]
        source_pin = excluded_run["source"]["reviewedCandidates"]
        source_path = self.inputs / source_pin["path"]
        source = json.loads(source_path.read_bytes())
        source["cases"][0]["prompt"] = "Private rejected request"
        source_path.write_bytes(encoded(source))
        source_pin["sha256"] = sha(source_path.read_bytes())
        mixed_run["exclusions"] = [{"caseId": mixed_run["selections"].pop()["caseId"], "reason": "label-uncertain"}]
        mixed_run["selections"].pop()
        receipt_path = self.root / "review.json"
        result = self.cli("--review-receipt", receipt_path)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse(self.output.exists())
        receipt_raw = receipt_path.read_bytes()
        receipt = json.loads(receipt_raw)
        self.assertEqual(receipt["format"], "trollm.training-review-receipt.v1")
        self.assertEqual(receipt["counts"]["accepted"], 22)
        self.assertEqual(receipt["counts"]["excluded"], 4)
        self.assertIsNone(receipt["counts"]["unadjudicated"])
        self.assertEqual(receipt["counts"]["excludedByReason"]["privacy"], 3)
        self.assertEqual(receipt["counts"]["excludedByReason"]["label-uncertain"], 1)
        run_receipt = next(run for run in receipt["runs"] if run["runId"] == excluded_run["runId"])
        self.assertEqual(run_receipt["accepted"], 0)
        self.assertEqual(run_receipt["exclusions"], excluded_run["exclusions"])
        self.assertEqual(run_receipt["source"]["candidateFileSha256"], source_pin["sha256"])
        self.assertEqual(receipt["approvalSha256"], sha(self.approval_file.read_bytes()))
        self.assertEqual(stat.S_IMODE(receipt_path.stat().st_mode), 0o600)
        self.assertNotIn(str(self.root).encode(), receipt_raw)
        self.assertNotIn(b"Private rejected request", receipt_raw)
        self.assertNotIn(b"authored-synthetic-fixture", receipt_raw)
        self.assertNotEqual(self.cli("--review-receipt", receipt_path).returncode, 0)
        self.assertEqual(receipt_path.read_bytes(), receipt_raw)

        built = self.cli("--approval", self.output)
        self.assertEqual(built.returncode, 0, built.stderr)
        self.assertEqual(json.loads(built.stdout), {key: receipt[key] for key in ("manifestSha256", "splits")})
        self.assertEqual(load_dataset(self.output)[1], receipt["manifestSha256"])
        self.assertEqual({path.name for path in self.output.iterdir()}, {"manifest.json", "train.jsonl", "test.jsonl"})
        for path in self.output.iterdir():
            body = path.read_bytes()
            self.assertNotIn(excluded_run["runId"].encode(), body)
            self.assertNotIn(source_pin["sha256"].encode(), body)
            self.assertNotIn(b"Private rejected request", body)
        self.assertNotIn(excluded_run["runId"], built.stdout)

    def test_reject_duplicate_unknown_or_unbounded_exclusion_decisions(self):
        first = self.approval["runs"][0]
        chosen = first["selections"][0]["caseId"]
        original = first["selections"].pop()
        valid = {"caseId": original["caseId"], "reason": "privacy"}
        for excluded, error in (
            ([{"caseId": chosen, "reason": "privacy"}], "Duplicate or conflicting"),
            ([valid, dict(valid, reason="duplicate")], "Duplicate or conflicting"),
            ([dict(valid, reason="Private rejected request")], "Unknown exclusion reason"),
            ([dict(valid, label="Private label")], "Unexpected JSON fields"),
            ([dict(valid, caseId="absent")], "was not found"),
        ):
            first["exclusions"] = excluded
            with self.subTest(error=error), self.assertRaisesRegex(TrainingError, error):
                self.build()
        first["exclusions"] = [valid]
        with patch.object(build_dataset, "MAX_ROWS", 26), self.assertRaisesRegex(TrainingError, "decision count"):
            self.build()
        self.approval["consent"]["datasetPreparation"] = False
        receipt_path = self.root / "receipt.json"
        failed = self.cli("--review-receipt", receipt_path)
        self.assertEqual((failed.returncode, failed.stdout), (1, ""))
        self.assertIn("Explicit consent", failed.stderr)
        self.assertFalse(receipt_path.exists())
        self.assertFalse(self.output.exists())

    def test_excluding_an_entire_split_prevents_dataset_export(self):
        for run in self.approval["runs"]:
            if run["split"] == "test":
                run["exclusions"] = [{"caseId": case["caseId"], "reason": "out-of-scope"} for case in run["selections"]]
                run["selections"] = []
        with self.assertRaisesRegex(TrainingError, "Both training and held-out splits must contain accepted cases"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_reject_unconsented_unreviewed_and_source_changes(self):
        self.approval["consent"]["datasetPreparation"] = False
        with self.assertRaisesRegex(TrainingError, "Explicit consent"):
            self.build()
        self.approval["consent"]["datasetPreparation"] = True
        first = self.approval["runs"][0]
        first["selections"][0]["reviewed"] = False
        with self.assertRaisesRegex(TrainingError, "explicit review"):
            self.build()
        first["selections"][0]["reviewed"] = True
        source = self.inputs / first["source"]["reviewedCandidates"]["path"]
        source.write_bytes(source.read_bytes() + b" ")
        with self.assertRaisesRegex(TrainingError, "source fingerprint"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_refuse_cross_split_shared_run_scenario_and_normalized_prompt(self):
        runs = self.approval["runs"]
        first_test = next(run for run in runs if run["split"] == "test")
        initial_run_id = first_test["runId"]
        first_test["runId"] = runs[0]["runId"]
        with self.assertRaisesRegex(TrainingError, "run grouping"):
            self.build()
        first_test["runId"] = initial_run_id
        selection = first_test["selections"][0]
        initial_scenario = selection["scenario"]
        selection["scenario"] = runs[0]["selections"][0]["scenario"]
        with self.assertRaisesRegex(TrainingError, "shared scenario"):
            self.build()
        selection["scenario"] = initial_scenario
        train_source = json.loads((self.inputs / runs[0]["source"]["reviewedCandidates"]["path"]).read_bytes())
        test_ref = first_test["source"]["reviewedCandidates"]
        test_path = self.inputs / test_ref["path"]
        test_source = json.loads(test_path.read_bytes())
        test_source["cases"][0]["prompt"] = "  " + train_source["cases"][0]["prompt"].upper().replace(" ", "  ")
        raw = encoded(test_source)
        test_path.write_bytes(raw)
        test_ref["sha256"] = sha(raw)
        with self.assertRaisesRegex(TrainingError, "shared prompt"):
            self.build()

    def phone(self, path, run, prompt, sequence=2):
        self.use_capture(capture_prompt=prompt, receipt_prompt=prompt)
        event = json.loads((self.inputs / "events.jsonl").read_bytes().splitlines()[-1])
        content = json.loads((self.inputs / "capture.json").read_bytes())
        event.update(runId=run, seq=sequence, node="advise")
        content["runId"] = run
        content["calls"][0]["eventSeq"] = sequence
        slot = fingerprint("reasoner")
        event_hash = sha(encoded(event))
        row = {key: event[key] for key in ("seq", "modelIo", "grammarSha256", "requestPromptSha256", "requestPromptUtf8Bytes")}
        row.update(slotSha256=slot, eventSha256=event_hash, taskRefSha256=fingerprint("advise"), nodeSha256=fingerprint("advise"))
        report = {"format": "trollm.android-diagnostic.v1", "level": "content", "runId": run, "workerId": "worker-" + str(sequence),
                  "nativeRuntime": "trollm-uniffi", "flowSha256": "1" * 64, "installationSha256": "2" * 64,
                  "models": [{"slotSha256": slot, "modelSha256": "3" * 64}], "content": content, "modelCalls": [row],
                  "journals": {"main": {"firstSequenceExclusive": sequence - 1, "sourceLastSeq": sequence,
                                       "records": [{"event": event, "originalSha256": event_hash}]}}}
        path.write_bytes(encoded(report))
        return path

    def test_draft_from_phone_needs_consent_and_independent_labels(self):
        first = self.phone(self.root / "a.json", "alpha", "Select a product.")
        resumed = self.phone(self.root / "a2.json", "alpha", "Select a carrier.", 5)
        second = self.phone(self.root / "b.json", "bravo", "Choose the document.")
        draft_path = self.root / "approval.json"
        draft = phone_evidence.draft([("train", first), ("train", resumed), ("test", second)], draft_path)
        self.assertEqual([len(run["selections"]) for run in draft["runs"]], [2, 1])
        draft_path.write_bytes(encoded(draft))
        self.assertNotIn("Select a product", draft_path.read_text())
        with self.assertRaisesRegex(TrainingError, "Explicit consent"):
            build_dataset.build(draft_path, self.output)
        draft["consent"] = {"datasetPreparation": True, "reference": "fixture permission"}
        for run in draft["runs"]:
            for selection in run["selections"]:
                selection.update(label="independent label", scenario=run["runId"], reviewed=True)
        draft_path.write_bytes(encoded(draft))
        result = build_dataset.build(draft_path, self.output)
        rows, digest = load_dataset(self.output)
        self.assertEqual(result["manifestSha256"], digest)
        self.assertEqual(rows["train"][0]["label"], "independent label")
        self.assertEqual(rows["test"][0]["prompt"], "Choose the document.")
        manifest = json.loads((self.output / "manifest.json").read_bytes())
        self.assertEqual(set(manifest["sources"][0]["callEvidence"]), {"2", "5"})
        with self.assertRaisesRegex(TrainingError, "one split"):
            phone_evidence.draft([("train", first), ("test", resumed)], draft_path)

    def test_phone_refuses_changed_projection_and_omits_redacted_prompts(self):
        path = self.phone(self.root / "only.json", "example", "Pick the parent.")
        original = json.loads(path.read_bytes())
        original["content"]["calls"][0]["request"]["prompt"] = "[redacted]"
        self.assertEqual(phone_evidence.phone_prompts(encoded(original))[1], {})
        original["modelCalls"][0]["eventSha256"] = "4" * 64
        with self.assertRaisesRegex(TrainingError, "disagrees"):
            phone_evidence.phone_prompts(encoded(original))

    def test_excluded_phone_case_keeps_original_worker_link_in_private_receipt(self):
        accepted = self.phone(self.inputs / "accepted.json", "alpha", "Select a product.")
        excluded = self.phone(self.inputs / "excluded.json", "alpha", "Private excluded phone request.", 5)
        test = self.phone(self.inputs / "test.json", "bravo", "Choose the document.")
        self.approval = phone_evidence.draft([("train", accepted), ("train", excluded), ("test", test)], self.approval_file)
        self.approval["consent"] = {"datasetPreparation": True, "reference": "fixture permission"}
        train, held_out = self.approval["runs"]
        excluded_case = train["selections"].pop()["caseId"]
        train["exclusions"] = [{"caseId": excluded_case, "reason": "privacy"}]
        for run in (train, held_out):
            run["selections"][0].update(scenario=run["runId"], label="independent label", reviewed=True)
        self.build()
        receipt_path = self.root / "receipt.json"
        self.assertEqual(self.cli("--review-receipt", receipt_path).returncode, 0)
        receipt_raw = receipt_path.read_bytes()
        receipt_run = json.loads(receipt_raw)["runs"][0]
        checkpoint_pin = sha(excluded.read_bytes())
        excluded_event = json.loads(excluded.read_bytes())["modelCalls"][0]["eventSha256"]
        self.assertEqual(receipt_run["exclusions"], [{"caseId": excluded_case, "reason": "privacy",
                                                   "checkpointSha256": checkpoint_pin, "eventSha256": excluded_event,
                                                   "workerId": "worker-5",
                                                   "evidenceBasis": "android-main-event-and-model-receipt"}])
        self.assertEqual(receipt_run["source"]["workers"][1]["workerId"], "worker-5")
        self.assertNotIn(b"Private excluded phone request", receipt_raw)
        manifest_raw = (self.output / "manifest.json").read_bytes()
        self.assertNotIn(checkpoint_pin.encode(), manifest_raw)
        self.assertNotIn(excluded_event.encode(), manifest_raw)
        self.assertNotIn(b"worker-5", manifest_raw)
        self.assertEqual(set(json.loads(manifest_raw)["sources"][0]["callEvidence"]), {"2"})

        original = excluded.read_bytes()
        for variant in ("redacted", "no-calls", "absent", "receipts-only"):
            modified = json.loads(original)
            if variant == "redacted":
                modified["content"]["calls"][0]["request"]["prompt"] = "[possible credential withheld]"
                modified["contentProvenance"] = {"redactedFields": 1, "exactReplay": False,
                                                 "canonicalOriginalSha256": "5" * 64}
            elif variant == "no-calls":
                modified["content"].update(calls=[], omittedCalls=1)
            elif variant == "absent":
                modified["content"] = None
            else:
                modified.update(level="receipts", omittedReceipts=2)
                del modified["journals"]
                del modified["content"]
                numeric = modified["modelCalls"][0]
                numeric.update(failed=False, finishReason="stop", modelCallOrdinal=1)
                numeric["modelIo"]["maxDuration"] = {"secs": None, "nanos": None}
            excluded.write_bytes(encoded(modified))
            train["source"]["androidDiagnostics"][1]["sha256"] = sha(excluded.read_bytes())
            with self.subTest(variant=variant):
                local = self.root / (variant + ".json")
                receipt_proc = self.cli("--review-receipt", local)
                self.assertEqual(receipt_proc.returncode, 0, receipt_proc.stderr)
                built = self.cli("--approval", self.root / (variant + "-dataset"))
                self.assertEqual(built.returncode, 0, built.stderr)
                receipt = json.loads(local.read_bytes())
                self.assertEqual(receipt["manifestSha256"], json.loads(built.stdout)["manifestSha256"])
                case = receipt["runs"][0]["exclusions"][0]
                expected_basis = ("android-checkpoint-model-receipt" if variant == "receipts-only"
                                  else "android-main-event-and-model-receipt")
                self.assertEqual(case["evidenceBasis"], expected_basis)
        duplicate = self.inputs / "duplicate-worker.json"
        duplicate.write_bytes(original)
        refs = train["source"]["androidDiagnostics"]
        refs.append({"path": duplicate.name, "sha256": checkpoint_pin})
        result = self.cli("--review-receipt", self.root / "duplicate.json")
        self.assertIn("one checkpoint per worker", result.stderr)
        refs.pop()
        bad_outcome = json.loads(excluded.read_bytes())
        bad_outcome["modelCalls"][0]["trialOutcome"] = "timeout"
        excluded.write_bytes(encoded(bad_outcome))
        refs[1]["sha256"] = sha(excluded.read_bytes())
        result = self.cli("--review-receipt", self.root / "bad-outcome.json")
        self.assertIn("Invalid Android numerical model outcome", result.stderr)
        excluded.write_bytes(original)
        train["source"]["androidDiagnostics"][1]["sha256"] = checkpoint_pin
        pending = self.root / "invalid.json"
        train["exclusions"][0]["caseId"] = "6"
        result = self.cli("--review-receipt", pending)
        self.assertIn("phone request is missing", result.stderr)
        train["exclusions"][0]["caseId"] = excluded_case
        source_ref = train["source"]["androidDiagnostics"][1]
        train["source"]["androidDiagnostics"][1] = held_out["source"]["androidDiagnostics"][0]
        result = self.cli("--review-receipt", pending)
        self.assertIn("phone checkpoints belong to different runs", result.stderr)
        train["source"]["androidDiagnostics"][1] = source_ref
        bad = json.loads(original)
        bad["content"]["calls"][0]["request"]["prompt"] = "Unmarked incorrect prompt."
        excluded.write_bytes(encoded(bad))
        train["source"]["androidDiagnostics"][1]["sha256"] = sha(excluded.read_bytes())
        result = self.cli("--review-receipt", pending)
        self.assertIn("Retained phone request disagrees", result.stderr)
        bad = json.loads(original)
        bad["modelCalls"][0]["eventSha256"] = "4" * 64
        excluded.write_bytes(encoded(bad))
        train["source"]["androidDiagnostics"][1]["sha256"] = sha(excluded.read_bytes())
        result = self.cli("--review-receipt", pending)
        self.assertIn("disagrees with the linked model event", result.stderr)
        self.assertFalse(pending.exists())

    def test_manifest_byte_limit_applies_to_both_cli_modes_before_writing(self):
        train = self.phone(self.inputs / "train-phone.json", "alpha", "Select a product.")
        test = self.phone(self.inputs / "test-phone.json", "bravo", "Choose the document.")
        self.approval = phone_evidence.draft([("train", train), ("test", test)], self.approval_file)
        self.approval["consent"] = {"datasetPreparation": True, "reference": "fixture permission"}
        for run in self.approval["runs"]:
            run["selections"][0].update(scenario=run["split"], label="Independent label", reviewed=True)
        self.build()
        manifest_bytes = (self.output / "manifest.json").stat().st_size
        self.assertLess(self.approval_file.stat().st_size, manifest_bytes)
        for mode in ("--approval", "--review-receipt"):
            out = self.root / mode[2:]
            cli = ["build_dataset.py", mode, str(self.approval_file), "--output", str(out)]
            with self.subTest(mode=mode), patch.object(sys, "argv", cli):
                with patch.object(build_dataset, "MAX_APPROVAL", manifest_bytes - 1), \
                        patch("sys.stderr") as stderr, self.assertRaises(SystemExit) as failure:
                    build_dataset.main()
                self.assertEqual(failure.exception.code, 1)
                stderr.write.assert_called_once_with("Dataset manifest exceeds its byte limit.\n")
                self.assertFalse(out.exists())
                with patch.object(build_dataset, "MAX_APPROVAL", manifest_bytes), patch("sys.stdout"):
                    build_dataset.main()
                self.assertTrue(out.exists())

    def use_capture(self, slot="reasoner", capture_prompt="Verified input", receipt_prompt="Verified input"):
        first = self.approval["runs"][0]
        run = first["runId"]
        response = "Captured original output is separate from the authored label."
        request = {"prompt": capture_prompt, "grammarGbnf": None, "maxTokens": 30, "maxDuration": None, "stop": []}
        capture = encoded({
            "format": "trollm.model-call-capture.v1", "runId": run, "omittedCalls": 0,
            "calls": [{"eventSeq": 2, "request": request, "responseText": response}],
        })
        event = {
            "type": "model_call", "slot": slot, "taskRef": "advise", "runId": run, "seq": 2, "ts": 1.0,
            "requestPromptSha256": fingerprint(receipt_prompt), "requestPromptUtf8Bytes": len(receipt_prompt.encode()),
            "grammarSha256": None, "failed": False,
            "attemptContext": {"attempt": 1, "epoch": "first", "plan": "test", "node": "advice", "frameDepth": 1},
            "modelCallOrdinal": 1,
            "modelIo": {"format": "trollm.model-io.v1", "firstSampledTokenMs": None, "maxTokens": 30,
                        "maxDuration": None, "stopSha256": [],
                        "response": {"utf8Bytes": len(response.encode()), "sha256": fingerprint(response)}},
        }
        journal = encoded({"type": "run_started", "runId": run, "seq": 1, "ts": 0.0}) + encoded(event)
        (self.inputs / "capture.json").write_bytes(capture)
        (self.inputs / "events.jsonl").write_bytes(journal)
        first["source"] = {"journal": {"path": "events.jsonl", "sha256": sha(journal)},
                           "capture": {"path": "capture.json", "sha256": sha(capture)}}
        first["selections"] = [{"caseId": "2", "scenario": "materials", "label": "Separately reviewed label", "reviewed": True}]
        return run

    def test_joins_verified_prompt_without_copying_original_response(self):
        run = self.use_capture()
        self.build()
        data, _ = load_dataset(self.output)
        row = next(item for item in data["train"] if item["runId"] == run)
        self.assertEqual(row["prompt"], "Verified input")
        self.assertEqual(row["label"], "Separately reviewed label")
        self.assertNotIn("Captured original output", (self.output / "train.jsonl").read_text())

    def test_reject_changed_capture_even_if_source_reference_is_updated(self):
        self.use_capture(capture_prompt="Altered input!")
        with self.assertRaisesRegex(build_dataset.EvidenceError, "Prompt digest mismatch"):
            self.build()

    def test_native_exclusion_requires_verified_call_in_its_contiguous_run(self):
        self.use_capture()
        first = self.approval["runs"][0]
        first["selections"] = []
        first["exclusions"] = [{"caseId": "2", "reason": "out-of-scope"}]
        receipt_path = self.root / "receipt.json"
        self.assertEqual(self.cli("--review-receipt", receipt_path).returncode, 0)
        receipt_raw = receipt_path.read_bytes()
        native = next(run for run in json.loads(receipt_raw)["runs"] if run["runId"] == first["runId"])
        self.assertEqual(native["source"], {"kind": "verified-capture", "journalSha256": first["source"]["journal"]["sha256"],
                                            "captureSha256": first["source"]["capture"]["sha256"]})
        event_raw = (self.inputs / "events.jsonl").read_bytes().splitlines()[-1]
        self.assertEqual(native["exclusions"], [dict(first["exclusions"][0], eventSha256=sha(event_raw),
                                                    evidenceBasis="native-main-journal-model-io")])
        for content in (b"Verified input", b"Captured original output", b"Separately reviewed label"):
            self.assertNotIn(content, receipt_raw)

        original_run = first["runId"]
        first["runId"] = "other-run"
        with self.assertRaisesRegex(TrainingError, "contiguous main journal"):
            self.build()
        first["runId"] = original_run
        journal_path = self.inputs / "events.jsonl"
        start, event = map(json.loads, journal_path.read_bytes().splitlines())
        event["seq"] = 3
        journal_path.write_bytes(encoded(start) + encoded(event))
        first["source"]["journal"]["sha256"] = sha(journal_path.read_bytes())
        capture_path = self.inputs / "capture.json"
        capture = json.loads(capture_path.read_bytes())
        capture["calls"][0]["eventSeq"] = 3
        capture_path.write_bytes(encoded(capture))
        first["source"]["capture"]["sha256"] = sha(capture_path.read_bytes())
        first["exclusions"][0]["caseId"] = "3"
        with self.assertRaisesRegex(TrainingError, "contiguous main journal"):
            self.build()
        self.assertFalse(self.output.exists())

    def test_native_missing_capture_can_be_excluded_but_cannot_be_accepted(self):
        self.use_capture()
        first = self.approval["runs"][0]
        capture_path = self.inputs / "capture.json"
        capture = json.loads(capture_path.read_bytes())
        capture.update(calls=[], omittedCalls=1)
        capture_path.write_bytes(encoded(capture))
        first["source"]["capture"]["sha256"] = sha(capture_path.read_bytes())
        receipt_path = self.root / "receipt.json"
        result = self.cli("--approval", self.output)
        self.assertIn("prose reasoner request", result.stderr)
        first["selections"] = []
        first["exclusions"] = [{"caseId": "2", "reason": "insufficient-evidence"}]
        result = self.cli("--review-receipt", receipt_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.cli("--approval", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["manifestSha256"], json.loads(receipt_path.read_bytes())["manifestSha256"])
        self.assertNotIn(first["runId"], (self.output / "manifest.json").read_text())
        first["exclusions"][0]["caseId"] = "1"
        result = self.cli("--review-receipt", self.root / "non-model.json")
        self.assertIn("lacks a recorded model event", result.stderr)
        first["exclusions"][0]["caseId"] = "3"
        result = self.cli("--review-receipt", self.root / "omission.json")
        self.assertIn("Approved call was not found", result.stderr)
        self.assertFalse((self.root / "omission.json").exists())

    def test_require_a_reasoner_and_recheck_dataset_bytes(self):
        self.use_capture(slot="coder")
        with self.assertRaisesRegex(TrainingError, "prose reasoner"):
            self.build()
        self.use_capture()
        self.build()
        path = self.output / "test.jsonl"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(TrainingError, "split fingerprint"):
            load_dataset(self.output)


if __name__ == "__main__":
    unittest.main()
