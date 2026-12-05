"""Exercise multi-run source verification through both the candidate and native replay entry points."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace

import jsonschema

import candidate
import compare_fitness
import protocol
from . import coder, compare, worker_sources
from .test_android_segments import build_dataset, bundle, document, phone_evidence, worker_archive


class WorkerSourceFiles:
    def write(self, name, value):
        file = self.root / name
        file.write_bytes(document(value))
        return file

    def write_index(self, workers):
        return self.write("selected.json", {"format": worker_sources.FORMAT, "casePackSha256": self.pack_pin,
                                            "workers": workers})


class WorkerSourcesTest(WorkerSourceFiles, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.flow = self.root / "original.tar"
        self.installation, self.entry, self.bundle_pin = bundle(self.flow)
        self.queries = {"first": "Choose the first.", "second": "Choose the second."}
        self.pack = {"format": protocol.PACK, "id": "selection", "cases": [
            {"id": key, "scenario": key, "query": query, "reference": "Reviewed.", "rubric": "exact-text"}
            for key, query in self.queries.items()]}
        self.pack_file = self.write("cases.json", self.pack)
        self.pack_pin = protocol.load_pack(self.pack_file)[1]
        self.workers = [self.worker("first", finish="length"), self.worker("second", failed=True)]
        self.index = self.write_index(self.workers)

    def worker(self, key, *, name=None, **options):
        options = {"max_tokens": 24, "duration": {"secs": 120, "nanos": 0}, "stops": [], **options}
        manifest = worker_archive(self.root / (name or key), self.installation, self.entry, self.queries[key], **options)
        return {"manifest": str(manifest.relative_to(self.root)), "manifestSha256": compare.sha(manifest.read_bytes()),
                "cases": [{"caseId": key, "eventSeq": 121}]}

    def select(self):
        return worker_sources.selected_worker_requests(self.queries, self.pack_pin, self.index, self.flow, self.bundle_pin)

    def handoff_args(self):
        weights = self.root / "synthetic.gguf"
        weights.write_bytes(b"GGUF-example")
        pin = compare.sha(weights.read_bytes())
        model = self.write("model.json", {"label": "synthetic", "url": "urn:sha256:" + pin, "sha256": pin,
                                          "sizeBytes": weights.stat().st_size, "ctx": 256, "temperature": 0, "topP": 1})
        return SimpleNamespace(pack=self.pack_file, model=model, weights=weights, output=self.root / "handoff",
                               journal=None, capture=None, requests=None, conversion_report=None, worker_sources=self.index,
                               original_bundle=self.flow, original_bundle_sha256=self.bundle_pin)

    def schema(self, name, value):
        schema = json.loads((protocol.ROOT / "schemas" / name).read_bytes())
        jsonschema.Draft202012Validator(schema).validate(value)

    def test_handoff_rechecks_two_independent_runs_with_the_same_sequence(self):
        args = self.handoff_args()
        candidate.create(args)
        record = json.loads((args.output / "candidate.json").read_bytes())
        self.schema("worker-request-selection.v1.schema.json", json.loads(self.index.read_bytes()))
        self.schema("candidate-handoff.v1.schema.json", record)
        self.assertFalse(candidate.verify(args.output)["originalReceiptsRechecked"])
        self.assertTrue(candidate.verify(args.output, args)["originalReceiptsRechecked"])
        self.assertEqual(record["caseBounds"], {"first": [24, 120], "second": [24, 120]})
        source = record["requestSource"]
        first, second = source["cases"]["first"], source["cases"]["second"]
        self.assertEqual((first["eventSeq"], second["eventSeq"]), (121, 121))
        self.assertNotEqual(first["runSha256"], second["runSha256"])
        self.assertEqual((first["sourceCallFailed"], first["sourceFinishReason"], first["sourceResponseSha256"]),
                         (False, "length", compare.digest("Synthetic old reply")))
        self.assertEqual((second["sourceCallFailed"], second["sourceFinishReason"], second["sourceResponseSha256"]),
                         (True, None, None))
        self.assertNotIn("Synthetic old reply", json.dumps(record))
        self.assertNotIn("Reviewed.", json.dumps(record))
        self.assertNotIn(str(self.root), json.dumps(record))
        self.workers[1]["manifestSha256"] = "0" * 64
        self.write_index(self.workers)
        with self.assertRaisesRegex(protocol.EvidenceError, "manifest fingerprint"):
            candidate.verify(args.output, args)

    def test_case_coverage_event_identity_and_original_parts_are_verified(self):
        run_id = json.loads((self.root / self.workers[0]["manifest"]).read_bytes())["runId"]
        variants = [
            ([self.workers[0]], "incomplete worker"),
            ([self.workers[0], self.workers[0]], "repeated manifest"),
            ([self.workers[0], self.worker("second", name="same-run", run_id=run_id)], "selected twice"),
            ([self.workers[0], self.worker("second", name="redacted", redacted=True)], "archive join"),
            ([self.workers[0], self.worker("second", name="omitted", missing_event=True)], "archive join"),
        ]
        for workers, error in variants:
            self.write_index(workers)
            with self.subTest(error=error), self.assertRaisesRegex(protocol.EvidenceError, error):
                self.select()
        self.write_index(self.workers)
        with self.assertRaisesRegex(protocol.EvidenceError, "reviewed case ID"):
            worker_sources.selected_worker_requests(dict(self.queries, second="Another prompt"), self.pack_pin,
                                                    self.index, self.flow, self.bundle_pin)
        part = (self.root / self.workers[0]["manifest"]).parent / "requests-001.jsonl"
        part.write_bytes(part.read_bytes().replace(b"Synthetic old reply", b"Different old reply"))
        with self.assertRaisesRegex(protocol.EvidenceError, "corrupt"):
            self.select()

    def test_segmented_dataset_uses_reviewed_labels_for_incomplete_original_answers(self):
        approval = self.root / "approval.json"
        groups = [(side, self.root / worker["manifest"]) for side, worker in zip(("train", "test"), self.workers)]
        reviewed = phone_evidence.draft(groups, approval)
        self.assertFalse(reviewed["consent"]["datasetPreparation"])
        reviewed["consent"] = {"datasetPreparation": True, "reference": "consented synthetic cases"}
        for run in reviewed["runs"]:
            run["selections"][0].update(scenario=run["split"], label="Reviewed answer", reviewed=True)
        approval.write_bytes(document(reviewed))
        output = self.root / "dataset"
        build_dataset.build(approval, output)
        for side in ("train", "test"):
            row = json.loads((output / (side + ".jsonl")).read_bytes())
            self.assertEqual(row["label"], "Reviewed answer")
            self.assertNotIn("Synthetic old reply", json.dumps(row))

    def test_android_pair_requires_the_same_original_events_for_identical_requests(self):
        args = self.handoff_args()
        candidate.create(args)
        baseline = args.output
        first_record = candidate.verified_handoff(baseline, args)[2]
        self.write_index(list(reversed(self.workers)))
        args.output = self.root / "same-origins"
        candidate.create(args)
        matching_record = candidate.verified_handoff(args.output, args)[2]
        refs = compare_fitness.android_worker_references([first_record, matching_record])
        self.assertEqual(refs["workerLineageSha256"], worker_sources.lineage_sha256(first_record["requestSource"]))
        self.assertFalse(refs["originalArchivesRecheckedByAnalyzer"])
        self.assertNotEqual(refs["retainedHandoffReferences"]["baseline"], refs["retainedHandoffReferences"]["candidate"])

        self.write_index([self.worker("first", name="new-run", finish="length"), self.workers[1]])
        args.output = self.root / "different-origin"
        candidate.create(args)
        self.assertTrue(candidate.verify(args.output, args)["originalReceiptsRechecked"])
        with self.assertRaisesRegex(protocol.EvidenceError, "different original worker events"):
            compare_fitness.android_blocks(baseline, args.output, [[]], [[]], "fixture", "unknown", "model")
        args.output = self.root / "authored"
        args.worker_sources = args.original_bundle = args.original_bundle_sha256 = None
        candidate.create(args)
        with self.assertRaisesRegex(protocol.EvidenceError, "different original worker events"):
            compare_fitness.android_blocks(baseline, args.output, [[]], [[]], "fixture", "unknown", "model")

    def test_tagged_source_alias_must_match_the_original_pack_and_case(self):
        self.queries = {"first": self.queries["first"]}
        target_pack = dict(self.pack, cases=self.pack["cases"][:1])
        self.pack_pin = protocol.load_pack(self.write("target.json", target_pack))[1]
        setup = {"format": "trollm.flow-setup.v1", "models": {"reasoner": {"sha256": "7" * 64,
                 "sizeBytes": 64, "url": "https://example.invalid/model.gguf"}},
                 "diagnosticEvaluation": {"casePackSha256": "b" * 64, "casesByTask": {"answer": "old-first"}}}
        self.installation, self.entry, self.bundle_pin = bundle(self.flow, setup=setup)
        tagged = self.worker("first", name="tagged", case_pack="b" * 64, case_id="old-first")
        tagged["sourceCasePackSha256"] = "b" * 64
        tagged["cases"][0]["sourceCaseId"] = "old-first"
        self.write_index([tagged])
        _, evidence = self.select()
        original = evidence["cases"]["first"]
        self.assertEqual((original["sourceCaseId"], original["sourceCasePackSha256"]), ("old-first", "b" * 64))
        tagged["cases"][0]["sourceCaseId"] = "old-second"
        self.write_index([tagged])
        with self.assertRaisesRegex(protocol.EvidenceError, "case ID"):
            self.select()
        for pack_pin, original_id, denial in (("c" * 64, "old-first", "installed setup"),
                                               ("b" * 64, "old-second", "installed task mapping")):
            other = self.worker("first", name=denial, case_pack=pack_pin, case_id=original_id)
            other["sourceCasePackSha256"] = pack_pin
            other["cases"][0]["sourceCaseId"] = original_id
            self.write_index([other])
            with self.assertRaisesRegex(protocol.EvidenceError, denial):
                self.select()

    def test_untagged_installation_refuses_a_fabricated_original_label(self):
        forged = self.worker("first", name="tag", case_id="first")
        self.write_index([forged, self.workers[1]])
        with self.assertRaisesRegex(protocol.EvidenceError, "installed task mapping"):
            self.select()

    def test_retained_references_require_one_consistent_original_case_mapping(self):
        _, source = self.select()
        for pin in (None, "a" * 64):
            changed = copy.deepcopy(source)
            changed["cases"]["first"].update(sourceCaseId="tag", sourceCasePackSha256=pin)
            with self.subTest(pin=pin), self.assertRaisesRegex(protocol.EvidenceError, "one installed case mapping"):
                worker_sources.check_source(changed, self.queries)

    def test_independent_case_errors_change_only_the_authored_evaluation_graph(self):
        args = self.handoff_args()
        candidate.create(args)
        strict = args.output
        args.output = self.root / "independent"
        args.continue_on_case_error = True
        candidate.create(args)
        _, _, record, verified = candidate.verified_handoff(args.output, args)
        self.schema("candidate-handoff.v1.schema.json", record)
        self.assertEqual(record["caseErrorPolicy"], "advance")
        self.assertTrue(verified["originalReceiptsRechecked"])

        def plan(directory):
            with tarfile.open(directory / "flow.tar") as archive:
                manifest = json.load(archive.extractfile("manifest.json"))
                return json.load(archive.extractfile(manifest["entryFlow"]))

        old, new = plan(strict), plan(args.output)
        self.assertNotEqual(old["id"], new["id"])
        self.assertEqual(old["limits"], new["limits"])
        for key in ("case-001", "case-002"):
            self.assertNotIn("onError", old["nodes"][key])
            self.assertEqual(new["nodes"][key]["onError"], {"retry": 0, "then": old["nodes"][key]["onVerified"]})
        with self.assertRaisesRegex(protocol.EvidenceError, "error policies differ"):
            compare_fitness.android_blocks(strict, args.output, [[]], [[]], "fixture", "unknown", "model")
        (args.output / "candidate.json").write_bytes(document({k:v for k,v in record.items() if k != "caseErrorPolicy"}))
        with self.assertRaisesRegex(protocol.EvidenceError, "archive, settings or source"):
            candidate.verify(args.output)

    def test_host_accepts_exact_stops_and_subsecond_bounds_that_phone_cannot_express(self):
        worker = self.worker("first", name="subsecond", duration={"secs": 2, "nanos": 4}, stops=["END"])
        self.write_index([worker, self.workers[1]])
        chosen, _ = self.select()
        self.assertEqual(chosen["first"][1]["stop"], ["END"])
        with self.assertRaisesRegex(protocol.EvidenceError, "represented exactly"):
            candidate.create(self.handoff_args())
        args = self.handoff_args()
        args.journal = self.root / "journal"
        with self.assertRaisesRegex(protocol.EvidenceError, "own case map"):
            candidate.create(args)

    def test_host_trials_bind_the_manifest_and_original_event_in_each_worker(self):
        probe = self.root / "scripted-probe"
        probe.write_text(f"#!{sys.executable}\n" + """
import json, sys
task = json.load(sys.stdin)
assert set(task) == {"request", "settings"}
assert task["request"]["prompt"].startswith("Choose the ")
assert task["request"]["maxTokens"] == 24
print(json.dumps({"finish":"stop","runtime":"llama.cpp","response":"Reviewed.","metrics":{"inputTokens":5}}))
""")
        probe.chmod(0o700)
        models = []
        for name in ("baseline", "candidate"):
            path = self.root / name
            path.write_bytes(b"GGUF" + name.encode())
            models.append((name, path, compare.sha(path.read_bytes()), probe, "scripted-test"))
        out = self.root / "native"
        args = SimpleNamespace(pack=self.pack_file, worker_sources=self.index, flow=self.flow, flow_sha256=self.bundle_pin,
                               output=out, candidate=models, context_tokens=256, temperature=0, top_p=1, seed=42,
                               repeat=1, watchdog_seconds=5, progress=False, retain_partial=False)
        self.assertEqual(compare.compare(args)["finishCounts"], {"stop": 4})
        proof = json.loads((out / "proof.json").read_bytes())
        rows = protocol.load_records(out / "observations.jsonl", self.pack, self.pack_pin)
        for row in rows:
            link = proof["source"]["cases"][row["trial"]["caseId"]]
            self.assertEqual(row["source"]["sha256"], link["segmentManifestSha256"])
        original = compare_fitness.host_block(out, self.pack, self.pack_pin, ["baseline", "candidate"])
        self.assertEqual(original.sources["workerLineageSha256"], worker_sources.lineage_sha256(proof["source"]))
        other = copy.deepcopy(original)
        other.sources["workerLineageSha256"] = "7" * 64
        with self.assertRaisesRegex(protocol.EvidenceError, "different original worker events"):
            compare_fitness.summarize(self.pack, self.pack_pin, [original, other])
        tampered = copy.deepcopy(proof)
        tampered["source"]["cases"]["first"]["eventSha256"] = "e" * 64
        (out / "proof.json").write_bytes(document(tampered))
        with self.assertRaisesRegex(protocol.EvidenceError, "request fingerprint"):
            compare_fitness.host_block(out, self.pack, self.pack_pin, ["baseline", "candidate"])


class CoderWorkerSourcesTest(WorkerSourceFiles, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.flow = self.root / "original.tar"
        self.original_pack_pin = "b" * 64
        self.setup = {"format": "trollm.flow-setup.v1", "diagnosticEvaluation": {
            "casePackSha256": self.original_pack_pin, "casesByTask": {"answer": "old-first", "sum": "old-second"}}}
        self.calculate = {"model": "coder", "tools": ["local.calculate"], "completion": "tool-result"}
        self.installation, self.entry, self.bundle_pin = bundle(
            self.flow, "coder", setup=self.setup, extra_tasks={"sum": self.calculate},
        )
        self.queries = {"first": "First reviewed query.", "second": "Second reviewed query."}
        self.label = {"kind": "tool", "server": "local", "tool": "calculate",
                      "args": {"operation": "add", "left": "2", "right": "3"}}
        self.pack = {"format": coder.FORMAT, "id": "coder-selection", "cases": [
            {"id": "first", "query": self.queries["first"], "label": {"kind": "prose", "text": "Reviewed prose."}},
            {"id": "second", "query": self.queries["second"], "label": self.label}]}
        self.pack_file = self.write("coder-cases.json", self.pack)
        self.pack_pin = compare.sha(self.pack_file.read_bytes())
        self.grammar = 'root ::= "test"'
        self.workers = [self.coder_worker("first", failed=True), self.coder_worker("second", finish="length")]
        self.index = self.write_index(self.workers)

    def coder_worker(self, case, *, name=None, **overrides):
        original_id = f"old-{case}"
        options = dict(slot="coder", case_pack=self.original_pack_pin, case_id=original_id)
        if case == "second":
            options.update(node="sum", task_ref="sum", grammar=self.grammar)
        options.update(overrides)
        manifest = worker_archive(self.root / (name or case), self.installation, options.pop("entry", self.entry),
                                  options.pop("prompt", self.queries[case]), **options)
        return {"manifest": str(manifest.relative_to(self.root)), "manifestSha256": compare.sha(manifest.read_bytes()),
                "sourceCasePackSha256": self.original_pack_pin,
                "cases": [{"caseId": case, "sourceCaseId": original_id, "eventSeq": 121}]}

    def coder_args(self):
        classifier = self.root / "classifier"
        classifier.write_text(f"#!{sys.executable}\n" + """
import json, sys
task = json.load(sys.stdin)
reply = task["reply"].strip()
assert task["mode"] in ("prose", "calculate")
if task["mode"] == "prose":
    print(json.dumps({"kind": "prose", "text": reply}))
else:
    assert reply.startswith("<tool_call>") and reply.endswith("</tool_call>")
    print(json.dumps(dict(kind="tool", **json.loads(reply.removeprefix("<tool_call>").removesuffix("</tool_call>")))))
""")
        classifier.chmod(0o700)
        candidates = []
        for name, engine, runtime in (("baseline", "llamaCpp", "llama.cpp"), ("alternate", "bitnet", "llama.cpp-bitnet")):
            probe = self.root / f"probe-{name}"
            tool_reply = '<tool_call>' + protocol.canonical({k: v for k, v in self.label.items() if k != "kind"}).decode() + '</tool_call>'
            probe.write_text(f"#!{sys.executable}\n" + f"""
import json, sys
task = json.load(sys.stdin)
assert set(task) == {{"request", "settings"}}
assert set(task["request"]) == {{"prompt", "grammarGbnf", "maxTokens", "maxDuration", "stop"}}
assert set(task["settings"]) == {{"contextTokens", "seed", "temperature", "topP"}}
prompt = task["request"]["prompt"]
assert prompt in {tuple(self.queries.values())!r}
grammar = task["request"]["grammarGbnf"]
assert grammar == ({self.grammar!r} if prompt.startswith("Second") else None)
assert {engine!r} == "llamaCpp" or grammar is None
response = {tool_reply!r} if grammar else "Reviewed prose."
print(json.dumps(dict(finish="stop", runtime={runtime!r}, response=response, metrics={{}})))
""")
            probe.chmod(0o700)
            model = self.root / f"model-{name}"
            model.write_bytes(b"GGUF" + name.encode())
            candidates.append((name, model, compare.sha(model.read_bytes()), probe, "scripted-test", engine))
        return SimpleNamespace(pack=self.pack_file, worker_sources=self.index, requests=None, journal=None, capture=None,
                               segments=None, segments_sha256=None, flow=self.flow, flow_sha256=self.bundle_pin,
                               output=self.root / "coder-result", candidate=candidates,
                               classifier=classifier, classifier_sha256=compare.sha(classifier.read_bytes()),
                               context_tokens=256, temperature=0, top_p=1, seed=42, repeat=1, watchdog_seconds=5)

    def test_coder_cli_replays_tagged_renamed_cases_and_retains_exact_worker_lineage(self):
        args = self.coder_args()
        command = [sys.executable, coder.__file__]
        for key in ("pack", "worker_sources", "flow", "flow_sha256", "classifier", "classifier_sha256", "output"):
            command.extend(["--" + key.replace("_", "-"), str(getattr(args, key))])
        for spec in args.candidate:
            command.extend(["--candidate", *map(str, spec)])
        run = subprocess.run(command, capture_output=True, check=False, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout)["candidates"], {
            "baseline": {"attempted": 2, "exact": 2, "outcomes": {"prose": 1, "tool": 1}},
            "alternate": {"attempted": 1, "exact": 1, "outcomes": {"prose": 1, "unsupported": 1}},
        })
        proof = json.loads((args.output / "proof.json").read_bytes())
        self.assertEqual(proof["source"]["kind"], worker_sources.SOURCE_KIND)
        self.assertEqual(proof["toolDispatches"], 0)
        self.assertEqual(proof["casePackSha256"], self.pack_pin)
        self.assertEqual(proof["source"]["workerSelectionSha256"], compare.sha(self.index.read_bytes()))
        self.assertNotIn("coverage", proof["source"])
        first, second = (proof["source"]["cases"][key] for key in ("first", "second"))
        self.assertEqual((first["sourceCaseId"], second["sourceCaseId"]), ("old-first", "old-second"))
        self.assertEqual((first["eventSeq"], second["eventSeq"]), (121, 121))
        for field in ("runSha256", "workerSha256", "segmentManifestSha256", "requestSha256", "eventSha256"):
            self.assertNotEqual(first[field], second[field])
        self.assertEqual((first["sourceCallFailed"], first["sourceFinishReason"], first["sourceResponseSha256"]),
                         (True, None, None))
        self.assertEqual((second["sourceCallFailed"], second["sourceFinishReason"], second["sourceResponseSha256"]),
                         (False, "length", compare.digest("Synthetic old reply")))
        self.assertNotIn("Synthetic old reply", json.dumps(proof))
        self.assertEqual(len((args.output / "raw-replies.jsonl").read_bytes().splitlines()), 3)
        keys = ("candidate", "caseId", "eventSeq", "modelSha256", "settingsSha256", "runtimeRevision",
                "requestSha256", "workerSelectionSha256", "casePackSha256", "classifierSha256", "driverSha256",
                "flowSha256", "repeat", "engine", "sourceManifestSha256", "sourceEventSha256", "sourceCaseSha256",
                "contractSha256")
        ids = set()
        for trial in proof["trials"]:
            link = proof["source"]["cases"][trial["caseId"]]
            self.assertEqual(trial["requestSha256"], link["requestSha256"])
            self.assertEqual(trial["sourceManifestSha256"], link["segmentManifestSha256"])
            self.assertEqual(trial["sourceEventSha256"], link["eventSha256"])
            self.assertEqual(trial["sourceCaseSha256"], compare.sha(protocol.canonical(link)))
            self.assertEqual(trial["id"], "coder-" + compare.sha(protocol.canonical({k: trial[k] for k in keys})))
            ids.add(trial["id"])
        self.assertEqual(len(ids), 4)
        args.repeat = 2
        args.output = self.root / "repeat"
        args.context_tokens = 2048
        args.watchdog_seconds = 150
        coder.compare(args)
        repeated = json.loads((args.output / "proof.json").read_bytes())
        self.assertEqual(repeated["source"], proof["source"])
        self.assertEqual(repeated["repeat"], 2)
        self.assertTrue(ids.isdisjoint(row["id"] for row in repeated["trials"]))

    def test_coder_rejects_ineligible_sources_and_binds_exact_label_file(self):
        args = self.coder_args()
        variants = [
            (self.coder_worker("second", name="wrong-prompt", prompt="Different"), "prompt or reviewed case ID"),
            (self.coder_worker("second", name="wrong-slot", slot="reasoner"), "recorded model pin"),
            (self.coder_worker("second", name="wrong-plan", entry="8" * 64), "entry-flow identity"),
            (self.coder_worker("second", name="wrong-task", node="step"), "authored task and model slot"),
            (self.coder_worker("second", name="wrong-grammar", grammar=None), "native grammar"),
            (self.coder_worker("second", name="missing-request-event", missing_event=True), "archive join"),
            (self.coder_worker("second", name="redacted-request", redacted=True), "archive join"),
            (self.workers[1] | {"manifestSha256": "0" * 64}, "manifest fingerprint"),
            (self.workers[1] | {"sourceCasePackSha256": "4" * 64}, "archive case-pack pin"),
        ]
        for worker, error in variants:
            with self.subTest(error=error), self.assertRaisesRegex(protocol.EvidenceError, error):
                self.write_index([self.workers[0], worker])
                coder.compare(args)
            self.assertFalse(args.output.exists())
        duplicate_target = self.workers[1] | {"cases": [self.workers[1]["cases"][0] | {"caseId": "first"}]}
        duplicate_event = self.workers[0] | {"cases": [*self.workers[0]["cases"], *self.workers[1]["cases"]]}
        for workers, error in (([self.workers[0], duplicate_target], "duplicate selected case"),
                               ([duplicate_event], "duplicate selected case or event sequence")):
            with self.subTest(error=error), self.assertRaisesRegex(protocol.EvidenceError, error):
                self.write_index(workers)
                coder.compare(args)
        self.write_index(self.workers)
        args.flow_sha256 = "2" * 64
        with self.assertRaisesRegex(protocol.EvidenceError, "bundle digest"):
            coder.compare(args)
        args.flow_sha256 = self.bundle_pin
        for attr in ("requests", "journal", "capture", "segments", "segments_sha256"):
            with self.subTest(attr=attr), self.assertRaisesRegex(protocol.EvidenceError, "own case map"):
                setattr(args, attr, "incompatible")
                coder.compare(args)
            setattr(args, attr, None)
        args.pack.write_bytes(args.pack.read_bytes() + b" ")
        with self.assertRaisesRegex(protocol.EvidenceError, "identify the reviewed case pack"):
            coder.compare(args)

    def test_coder_worker_request_with_original_grammar_rejection_is_eligible(self):
        refused = self.coder_worker("second", name="refused", finish="grammar-reject")
        self.write_index([self.workers[0], refused])
        reviewed_ids = []

        def check(case_id, event, task, node, root, request):
            reviewed_ids.append(case_id)
            coder.coder_contract(event, task, node, root, request)

        requests, source = worker_sources.selected_worker_requests(self.queries, self.pack_pin, self.index,
                                                                   self.flow, self.bundle_pin, check, slot="coder")
        self.assertEqual(reviewed_ids, ["first", "second"])
        self.assertEqual(set(requests["second"][1]), {"prompt", "grammarGbnf", "maxTokens", "maxDuration", "stop"})
        link = source["cases"]["second"]
        self.assertEqual(link["sourceFinishReason"], "grammar-reject")
        self.assertEqual(link["sourceResponseSha256"], compare.digest("Synthetic old reply"))

    def test_coder_single_segment_default_keeps_legacy_proof_and_ids(self):
        args = self.coder_args()
        self.installation, self.entry, args.flow_sha256 = bundle(self.flow, "coder")
        args.pack = self.write("legacy-pack.json", dict(self.pack, cases=self.pack["cases"][:1]))
        args.requests = self.write("legacy-map.json", {"format": compare.FORMAT,
                                                       "cases": [{"caseId": "first", "eventSeq": 121}]})
        args.segments = worker_archive(self.root / "legacy-worker", self.installation, self.entry,
                                       self.queries["first"], slot="coder")
        args.segments_sha256 = compare.sha(args.segments.read_bytes())
        args.worker_sources = None
        coder.compare(args)
        old_proof = json.loads((args.output / "proof.json").read_bytes())
        self.assertNotIn("repeat", old_proof)
        self.assertEqual(old_proof["source"]["kind"], "verified-android-worker-projections")
        self.assertEqual(old_proof["source"]["scope"], "interrupted")
        self.assertEqual(old_proof["source"]["coverage"]["main"]["records"], 1)
        fields = ("candidate", "caseId", "eventSeq", "modelSha256", "settingsSha256", "runtimeRevision", "requestSha256")
        for trial in old_proof["trials"]:
            key = {field: trial[field] for field in fields}
            key["sourceSegmentManifestSha256"] = args.segments_sha256
            self.assertEqual(trial["id"], "coder-" + compare.sha(protocol.canonical(key)))
        args.output = self.root / "legacy-repeat"
        args.repeat = 2
        coder.compare(args)
        repeated = json.loads((args.output / "proof.json").read_bytes())
        self.assertEqual(repeated["source"], old_proof["source"])
        self.assertEqual(repeated["repeat"], 2)
        self.assertNotEqual(old_proof["trials"][0]["id"], repeated["trials"][0]["id"])
