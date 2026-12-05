"""Exercise the scoped worker archive handoff across selected local consumers."""

import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "scripts/android"), str(ROOT / "integrations/training")]

import build_dataset  # noqa: E402
import phone_evidence  # noqa: E402
import verify_segment_archive as segments  # noqa: E402
from . import worker_sources  # noqa: E402
from .compare import segmented_source_requests  # noqa: E402
from .coder import coder_contract  # noqa: E402


def document(value):
    return segments.canonical(value) + b"\n"


def bundle(path, slot="reasoner", *, calculator=False, setup=None, extra_tasks=None, routed=None):
    plan = {"id": "flow", "models": {slot: {"ctx": 2048}},
            "nodes": {"step": {"kind": "task", "taskRef": "answer"}}}
    task = {"model": slot, "tools": []}
    if calculator:
        task.update(tools=["local.calculate"], completion="tool-result")
    extra_tasks = extra_tasks or {}
    plan["nodes"].update({key: {"kind": "task", "taskRef": key} for key in extra_tasks})
    files = {}
    if routed:
        grants = ["flow.choose", "local.calculate"] if routed == "tool-or-route" else ["flow.choose"]
        task.update(tools=grants, completion=routed, prompt="choose.md")
        plan["nodes"]["step"].update(routes={"done": "end"}, onError={"retry": 1, "then": "end"})
        plan["nodes"]["end"] = {"kind": "end", "outcome": "succeeded"}
        if routed == "tool-or-route":
            plan["nodes"]["step"]["onVerified"] = "end"
        files["choose.md"] = b"Choose.\n"
    registry = {"schemaVersion": "ledger.task-registry.v1", "tasks": {"answer": task, **extra_tasks}}
    files["tasks.yaml"] = document(registry)
    if setup is not None:
        files["setup.json"] = document(setup)
        plan["setup"] = {"path": "setup.json", "sha256": segments.sha(files["setup.json"])}
    files["flow.flow.yaml"] = document(plan)
    manifest = document({"format": "trollm.flow-bundle.v1", "entryFlow": "flow.flow.yaml",
                         "taskRegistry": "tasks.yaml",
                         "files": [{"path": name, "sha256": segments.sha(raw)} for name, raw in files.items()]})
    with tarfile.open(path, "w") as archive:
        for name, raw in (files | {"manifest.json": manifest}).items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            archive.addfile(info, io.BytesIO(raw))
    return segments.sha(manifest), segments.sha(files["flow.flow.yaml"]), segments.sha(path.read_bytes())


def worker_archive(folder, installation, entry, prompt, *, slot="reasoner", run_id=None,
                   depth=1, redacted=False, failed=False, missing_event=False, seq=121, grammar=None,
                   finish="stop", max_tokens=14, duration=None, stops=("END",), case_pack=None, case_id=None,
                   node="step", task_ref="answer", ordinal=1, attempt=1):
    folder.mkdir()
    run_id = run_id or str(uuid.uuid4())
    worker_id = str(uuid.uuid4())
    grammar_pin = None if grammar is None else segments.digest(grammar)
    request = {"prompt": prompt, "grammarGbnf": grammar, "maxTokens": max_tokens,
               "maxDuration": duration or {"secs": 2, "nanos": 4}, "stop": list(stops)}
    response = None if failed else "Synthetic old reply"
    call = {"eventSeq": seq, "request": request, "responseText": response}
    reply = None if failed else {"sha256": segments.digest(response), "utf8Bytes": len(response)}
    io = {"format": "trollm.model-io.v1", "firstSampledTokenMs": None, "maxTokens": request["maxTokens"],
          "maxDuration": request["maxDuration"], "stopSha256": [segments.digest(stop) for stop in stops], "response": reply}
    event = {"type": "model_call", "seq": seq, "runId": run_id, "ts": 1000, "slot": slot, "node": node,
             "taskRef": task_ref, "failed": failed, "modelIo": io, "grammarSha256": grammar_pin,
             "requestPromptSha256": segments.digest(prompt), "requestPromptUtf8Bytes": len(prompt.encode()),
             "finishReason": None if failed else finish, "modelCallOrdinal": ordinal,
             "attemptContext": {"plan": "flow", "node": node, "frameDepth": depth, "epoch": "fixture", "attempt": attempt}}
    event_sha = segments.sha(segments.canonical(event))
    receipt = {"seq": seq, "eventSha256": event_sha, "failed": failed, "modelCallOrdinal": ordinal,
               "finishReason": event["finishReason"],
               "slotSha256": segments.digest(slot), "taskRefSha256": segments.digest(task_ref),
               "nodeSha256": segments.digest(node), "requestPromptSha256": event["requestPromptSha256"],
               "requestPromptUtf8Bytes": event["requestPromptUtf8Bytes"], "grammarSha256": grammar_pin,
               "modelIo": io | {"response": reply or {"sha256": None, "utf8Bytes": None}}}
    if case_id is not None:
        receipt["caseId"] = case_id
    projected_call = call | {"request": request | {"prompt": "[possible credential withheld]"}} if redacted else call
    projection = {
        "receipts": (receipt, event_sha, 0), "requests": (projected_call, segments.sha(segments.canonical(call)), int(redacted)),
        "main": None if missing_event else (event, event_sha, 0), "proxy": None,
    }
    streams = {}
    for stream, selected in projection.items():
        coverage = {"firstSequenceExclusive": seq - 1 if stream != "proxy" else None,
                    "lastObservedSeq": (seq if selected else seq - 1) if stream != "proxy" else None,
                    "bytes": 0, "quotaBytes": segments.QUOTAS[stream], "omitted": 0, "parts": []}
        if selected is not None:
            data, original, redactions = selected
            raw = document({"stream": stream, "seq": seq, "originalSha256": original,
                            "redactedFields": redactions, "data": data})
            name = f"{stream}-001.jsonl"
            (folder / name).write_bytes(raw)
            coverage["bytes"] = len(raw)
            coverage["parts"] = [{"file": name, "bytes": len(raw), "sha256": segments.sha(raw),
                                  "records": 1, "firstSeq": seq, "lastSeq": seq}]
        streams[stream] = coverage
    manifest = folder / "manifest.json"
    manifest.write_bytes(document({
        "format": segments.FORMAT, "runId": run_id, "workerId": worker_id, "flowSha256": entry,
        "installationSha256": installation, "level": "content", "budget": "compact", "casePackSha256": case_pack,
        "models": [{"slotSha256": segments.digest(slot), "modelSha256": "7" * 64}], "workerState": "interrupted",
        "streams": streams,
    }))
    return manifest


class AndroidSegmentHandoffTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.flow = self.root / "flow.tar"
        self.installation, self.entry, self.bundle_sha = bundle(self.flow)
        self.selection = self.root / "selection.json"
        self.selection.write_bytes(document({"format": "trollm.replay-requests.v1",
                                             "cases": [{"caseId": "case", "eventSeq": 121}]}))

    def replay(self, manifest, **kwargs):
        return segmented_source_requests(
            {"case": "Fictional reviewed prompt"}, self.selection, manifest,
            kwargs.pop("pin", hashlib.sha256(manifest.read_bytes()).hexdigest()),
            self.flow, self.bundle_sha, **kwargs,
        )

    def worker(self, name, **kwargs):
        return worker_archive(self.root / name, kwargs.pop("installation", self.installation), self.entry,
                              kwargs.pop("prompt", "Fictional reviewed prompt"), **kwargs)

    def test_reasoner_cold_worker_projection_retains_only_verified_call_lineage(self):
        requests, evidence = self.replay(self.worker("ready"))
        self.assertEqual(requests["case"][0], 121)
        self.assertEqual(requests["case"][1]["stop"], ["END"])
        self.assertEqual(evidence["kind"], "verified-android-worker-projections")
        self.assertEqual(evidence["calls"]["case"]["recordedModelSha256"], "7" * 64)
        self.assertEqual(evidence["calls"]["case"]["planSha256"], self.entry)
        self.assertNotIn("journalSha256", evidence)
        self.assertNotIn("Synthetic old reply", json.dumps(evidence))

    def test_archive_requires_pin_exact_installation_frame_and_complete_unredacted_call(self):
        from verify_segment_archive import EvidenceError

        ready = self.worker("ready")
        with self.assertRaisesRegex(EvidenceError, "manifest fingerprint"):
            self.replay(ready, pin="5" * 64)
        for name, args, denial in (
            ("installation", {"installation": "0" * 64}, "exact installation"),
            ("depth", {"depth": 2}, "frame depth"),
            ("redacted", {"redacted": True}, "missing, failed, redacted"),
            ("failed", {"failed": True}, "missing, failed, redacted"),
            ("missing", {"missing_event": True}, "missing, failed, redacted"),
            ("wrong-prompt", {"prompt": "Different source text"}, "prompt or reviewed case ID"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(EvidenceError, denial):
                self.replay(self.worker(name, **args))

    def test_coder_keeps_its_own_contract(self):
        self.installation, self.entry, self.bundle_sha = bundle(self.flow, "coder")
        captured = self.worker("coder", slot="coder", ordinal=2)
        chosen, evidence = self.replay(
            captured, slot="coder", check_task=lambda _case, event, task, node, plan, request:
                self.assertEqual(coder_contract(event, task, node, plan, request)["mode"], "prose"),
        )
        self.assertEqual(chosen["case"][0], 121)
        self.assertEqual(evidence["calls"]["case"]["slot"], "coder")
        with self.assertRaisesRegex(segments.EvidenceError, "recorded model pin"):
            self.replay(captured)

    def test_routed_archives_apply_the_same_first_call_rule_to_each_input_mode(self):
        pack_pin = "b" * 64
        index = self.root / "workers.json"
        queries = {"case": "Fictional reviewed prompt"}

        def authored(_case, *context):
            coder_contract(*context)

        def selected(manifest):
            index.write_bytes(document({
                "format": worker_sources.FORMAT, "casePackSha256": pack_pin,
                "workers": [{"manifest": str(manifest.relative_to(self.root)),
                             "manifestSha256": segments.sha(manifest.read_bytes()),
                             "cases": [{"caseId": "case", "eventSeq": 121}]}],
            }))
            return worker_sources.selected_worker_requests(
                queries, pack_pin, index, self.flow, self.bundle_sha, authored, slot="coder",
            )

        for completion in ("flow-route", "tool-or-route"):
            with self.subTest(completion=completion):
                self.installation, self.entry, self.bundle_sha = bundle(self.flow, "coder", routed=completion)
                options = dict(slot="coder", grammar='root ::= "test"', attempt=2)
                original = self.worker(completion, **options)
                accepted, _ = self.replay(original, slot="coder", check_task=authored)
                failed = self.worker(completion + "-failed", failed=True, **options)
                requests, provenance = selected(failed)
                self.assertEqual(requests, accepted)
                self.assertTrue(provenance["cases"]["case"]["sourceCallFailed"])
                impossible = self.worker(completion + "-later-call", ordinal=2, **options)
                with self.assertRaisesRegex(segments.EvidenceError, "first model call"):
                    self.replay(impossible, slot="coder", check_task=authored)
                with self.assertRaisesRegex(segments.EvidenceError, "first model call"):
                    selected(impossible)

    def test_coder_admits_model_only_android_setup_and_refuses_setup_binding(self):
        setup = {"format": "trollm.flow-setup.v1", "models": {"coder": {
            "url": "https://example.invalid/example.gguf", "sha256": "7" * 64, "sizeBytes": 123,
        }}}
        grammar = 'root ::= "test"'

        def select(_case, event, task, node, plan, request):
            self.assertEqual(coder_contract(event, task, node, plan, request)["mode"], "calculate")

        self.installation, self.entry, self.bundle_sha = bundle(self.flow, "coder", calculator=True, setup=setup)
        capture = self.worker("model-setup", slot="coder", grammar=grammar)
        chosen, _ = self.replay(capture, slot="coder", check_task=select)
        self.assertEqual(chosen["case"][1]["grammarGbnf"], grammar)

        setup["input"] = {"toolArguments": {"local.calculate": {"fixed": {"right": 3}}}}
        self.installation, self.entry, self.bundle_sha = bundle(self.flow, "coder", calculator=True, setup=setup)
        capture = self.worker("bound-setup", slot="coder", grammar=grammar)
        with self.assertRaisesRegex(segments.EvidenceError, "Setup-bound calculator"):
            self.replay(capture, slot="coder", check_task=select)

    def test_draft_and_build_reverify_parts_and_require_independent_labels(self):
        first = self.worker("train")
        second = self.worker("test", prompt="Different reviewed held-out text")
        approval = self.root / "approval.json"
        draft = phone_evidence.draft([("train", first), ("test", second)], approval)
        self.assertFalse(draft["consent"]["datasetPreparation"])
        self.assertNotIn("Fictional reviewed", json.dumps(draft))
        self.assertNotIn("Synthetic old reply", json.dumps(draft))
        approval.write_bytes(document(draft))
        with self.assertRaisesRegex(ValueError, "Explicit consent"):
            build_dataset.build(approval, self.root / "pending")
        draft["consent"] = {"datasetPreparation": True, "reference": "local synthetic reviewed consent"}
        for ix, run in enumerate(draft["runs"]):
            run["selections"][0].update(scenario=f"group-{ix}", label=f"Independent label {ix}", reviewed=True)
        approval.write_bytes(document(draft))
        first_output = self.root / "dataset"
        build_dataset.build(approval, first_output)
        self.assertIn("Independent label", (first_output / "train.jsonl").read_text())
        self.assertNotIn("Synthetic old reply", (first_output / "train.jsonl").read_text())
        manifest = json.loads((first_output / "manifest.json").read_bytes())
        self.assertEqual(manifest["sources"][0]["workers"][0]["kind"], "android-worker-projections")
        (first.parent / "requests-001.jsonl").unlink()
        with self.assertRaises(FileNotFoundError):
            build_dataset.build(approval, self.root / "missing-part")

    def test_grouping_refuses_one_run_split_between_workers(self):
        first = self.worker("first")
        run_id = json.loads(first.read_bytes())["runId"]
        second = self.worker("second", run_id=run_id, seq=135)
        with self.assertRaisesRegex(ValueError, "belongs to one split"):
            phone_evidence.draft([("train", first), ("test", second)], self.root / "invalid.json")

    def test_dataset_exclusions_use_retained_segmented_receipts_and_cross_check_projections(self):
        first = self.worker("train")
        second = self.worker("test", prompt="Different reviewed held-out text")
        redacted = self.worker("redacted", prompt="Original private request", redacted=True)
        numerical = self.worker("numerical")
        unusable = self.worker("unusable", prompt="  ")
        numeric_manifest = json.loads(numerical.read_bytes())
        numeric_manifest["level"] = "receipts"
        numeric_manifest["streams"] = {"receipts": numeric_manifest["streams"]["receipts"]}
        numerical.write_bytes(document(numeric_manifest))

        approval_path = self.root / "approval.json"
        approval = phone_evidence.draft([("train", first), ("test", second)], approval_path)
        approval["consent"] = {"datasetPreparation": True, "reference": "local synthetic reviewed consent"}
        for run in approval["runs"]:
            run["selections"][0].update(scenario=run["split"], label="Independent label", reviewed=True)
        for path in (redacted, numerical, unusable):
            archive = json.loads(path.read_bytes())
            approval["runs"].append({"runId": archive["runId"], "split": "train", "selections": [],
                                     "source": {"androidDiagnostics": [{"path": str(path.relative_to(self.root)),
                                                                        "sha256": segments.sha(path.read_bytes())}]},
                                     "exclusions": [{"caseId": "121", "reason": "privacy"}]})
        approval_path.write_bytes(document(approval))
        result = build_dataset.build(approval_path, self.root / "dataset")
        receipt_path = self.root / "receipt.json"
        build_dataset.review_receipt(approval_path, receipt_path)
        receipt_raw = receipt_path.read_bytes()
        receipt = json.loads(receipt_raw)
        self.assertEqual(result["manifestSha256"], receipt["manifestSha256"])
        self.assertEqual(receipt["counts"]["excluded"], 3)
        bases = {case["evidenceBasis"] for run in receipt["runs"] for case in run["exclusions"]}
        self.assertEqual(bases, {"android-segmented-main-event-and-model-receipt", "android-segmented-model-receipt"})
        self.assertNotIn(b"Original private request", receipt_raw)
        dataset_manifest = (self.root / "dataset" / "manifest.json").read_bytes()
        for path in (redacted, numerical, unusable):
            self.assertNotIn(segments.sha(path.read_bytes()).encode(), dataset_manifest)

        pending = self.root / "invalid.json"
        numeric_run = approval["runs"][-2]
        numeric_run["exclusions"][0]["caseId"] = "122"
        approval_path.write_bytes(document(approval))
        with self.assertRaisesRegex(ValueError, "phone request is missing"):
            build_dataset.review_receipt(approval_path, pending)
        numeric_run["exclusions"][0]["caseId"] = "121"
        redacted_run = approval["runs"][-3]
        manifest = json.loads(redacted.read_bytes())
        manifest["streams"]["requests"]["firstSequenceExclusive"] -= 1
        redacted.write_bytes(document(manifest))
        redacted_run["source"]["androidDiagnostics"][0]["sha256"] = segments.sha(redacted.read_bytes())
        approval_path.write_bytes(document(approval))
        with self.assertRaisesRegex(ValueError, "disagree on the worker interval"):
            build_dataset.review_receipt(approval_path, pending)
        manifest["streams"]["requests"]["firstSequenceExclusive"] += 1

        main_part = redacted.parent / "main-001.jsonl"
        row = json.loads(main_part.read_bytes())
        row["data"]["modelIo"]["firstSampledTokenMs"] = 999
        main_part.write_bytes(document(row))
        report = manifest["streams"]["main"]
        report["parts"][0].update(sha256=segments.sha(main_part.read_bytes()), bytes=main_part.stat().st_size)
        report["bytes"] = main_part.stat().st_size
        redacted.write_bytes(document(manifest))
        redacted_run["source"]["androidDiagnostics"][0]["sha256"] = segments.sha(redacted.read_bytes())
        approval_path.write_bytes(document(approval))
        with self.assertRaisesRegex(ValueError, "event and numerical receipt disagree"):
            build_dataset.review_receipt(approval_path, pending)
        self.assertFalse(pending.exists())


if __name__ == "__main__":
    unittest.main()
