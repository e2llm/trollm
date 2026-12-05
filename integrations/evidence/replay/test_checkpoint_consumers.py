"""Exercise a reviewed content checkpoint through the local replay CLIs."""

import copy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import compare_fitness
import protocol
from . import checkpoint, coder, compare, frozen
from .test_android_segments import bundle, document, worker_archive
from .test_checkpoint import checkpoint_document


class CheckpointConsumersTest(unittest.TestCase):
    prompt = "Choose a result from synthetic input."
    reference = "Reviewed result."
    checkpoint_event_seq = 4

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, value):
        path = self.root / name
        path.write_bytes(document(value))
        return path

    def executable(self, name, body):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        path.chmod(0o700)
        return path

    def run_cli(self, script, *args, error=None):
        result = subprocess.run([sys.executable, "-B", script.__file__, *map(str, args)],
                                capture_output=True, check=False, text=True)
        if error is not None:
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertRegex(result.stderr, error)
            return None
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def source(self, *, name="reasoner", slot="reasoner", label=None, grammar=None, stops=(), **bundle_options):
        self.flow = self.root / f"{name}.tar"
        self.installation, self.entry, self.flow_pin = bundle(self.flow, slot, **bundle_options)
        case = {"id": "case", "query": self.prompt}
        if label is None:
            case.update(scenario="synthetic", reference=self.reference, rubric="exact-text")
        else:
            case["label"] = label
        self.pack_file = self.write(f"{name}-pack.json", {"format": protocol.PACK if label is None else coder.FORMAT,
                                                          "id": name, "cases": [case]})
        self.selection = self.write(f"{name}-selection.json", {"format": compare.FORMAT,
            "cases": [{"caseId": "case", "eventSeq": self.checkpoint_event_seq}]})
        capture = checkpoint_document(self.root, self.installation, self.entry, self.prompt,
                                      slot=slot, grammar=grammar, stops=stops)
        self.checkpoint_file = self.write(f"{name}-checkpoint.json", capture)
        return ["--pack", self.pack_file, "--requests", self.selection, "--flow", self.flow,
                "--flow-sha256", self.flow_pin]

    def checkpoint_args(self):
        return ["--checkpoint", self.checkpoint_file,
                "--checkpoint-sha256", compare.sha(self.checkpoint_file.read_bytes())]

    def candidates(self, response, suffix="", grammar=None, *, coder_probe=False):
        probe = self.executable("probe" + suffix, f"""
import json, sys
task = json.load(sys.stdin)
assert task["request"]["grammarGbnf"] == {grammar!r}
assert task["request"]["prompt"].startswith({self.prompt!r})
print(json.dumps(dict(finish="stop", runtime="llama.cpp", response={response!r}, metrics={{"inputTokens": 5}})))
""")
        flags = []
        for name in ("baseline", "candidate"):
            path = self.root / (name + suffix + ".gguf")
            path.write_bytes(b"GGUF-synthetic-" + name.encode())
            flags.extend(["--candidate", name, path, compare.sha(path.read_bytes()), probe, "scripted"])
            if coder_probe:
                flags.append("llamaCpp")
        return flags

    def read(self, path):
        return protocol.document(path.read_bytes())

    def test_checkpoint_reasoner_host_fitness_and_segmented_identity(self):
        common = self.source() + self.candidates(self.reference)
        output = self.root / "checkpoint-replay"
        self.assertEqual(self.run_cli(compare, *common, *self.checkpoint_args(), "--output", output),
                         {"trials": 2, "finishCounts": {"stop": 2}})
        proof = self.read(output / "proof.json")
        source = proof["source"]
        checkpoint_pin = compare.sha(self.checkpoint_file.read_bytes())
        self.assertEqual((source["kind"], source["checkpointSha256"]), (checkpoint.SOURCE_KIND, checkpoint_pin))
        self.assertNotIn("segmentManifestSha256", source)
        self.assertNotIn("Synthetic old reply", json.dumps(proof))
        self.assertNotIn(str(self.checkpoint_file), json.dumps(proof))
        self.assertEqual(set(source["cases"]), {"case"})
        link = source["cases"]["case"]
        checkpoint_source_pin = compare.sha(protocol.canonical(source))
        checkpoint_case_pin = compare.sha(protocol.canonical({
            "kind": checkpoint.SOURCE_KIND, "sourceSha256": checkpoint_source_pin, "caseId": "case"}))
        rows = [protocol.document(line) for line in (output / "observations.jsonl").read_bytes().splitlines()]
        by_trial = {row["trial"]["id"]: row for row in rows}
        for trial in proof["trials"]:
            row = by_trial[trial["id"]]
            self.assertEqual(trial["checkpointSha256"], checkpoint_pin)
            self.assertEqual(trial["checkpointCaseSha256"], checkpoint_case_pin)
            self.assertEqual(trial["sourceEventSha256"], link["eventSha256"])
            self.assertEqual(row["source"]["sha256"], checkpoint_case_pin)
            key = {k: v for k, v in row["trial"].items() if k != "id"}
            key.update({k: trial[k] for k in ("checkpointSha256", "checkpointCaseSha256", "sourceEventSha256",
                                               "requestSha256", "eventSeq")})
            self.assertEqual(trial["id"], "replay-" + compare.sha(protocol.canonical(key)))
        self.assertTrue(all(row["data"]["response"] == self.reference for row in rows
                            if row["axis"] == "semanticQuality"))
        fitness_args = ["host", "--pack", self.pack_file, "--compare", "baseline", "candidate", "--run", output]
        report = self.run_cli(compare_fitness, *fitness_args)
        self.assertEqual(report["pairedCaseBlocks"], 1)
        self.assertEqual(report["semanticQuality"]["paired"]["ties"], 1)
        self.assertEqual(report["blockEvidence"][0]["sources"]["sourceKind"], checkpoint.SOURCE_KIND)
        self.assertEqual(report["blockEvidence"][0]["sources"]["checkpointSourceSha256"], checkpoint_source_pin)
        self.assertFalse(report["blockEvidence"][0]["sources"]["originalCheckpointRecheckedByAnalyzer"])

        for field, value, error in (
            ("eventSha256", "0" * 64, "checkpoint pins differ"),
            ("requestSha256", "0" * 64, "original Android checkpoint evidence"),
        ):
            with self.subTest(field=field):
                changed = copy.deepcopy(proof)
                changed["source"]["cases"]["case"][field] = value
                self.write("checkpoint-replay/proof.json", changed)
                self.run_cli(compare_fitness, *fitness_args, error=error)
        changed = copy.deepcopy(proof)
        changed["source"]["segmentManifestSha256"] = checkpoint_pin
        self.write("checkpoint-replay/proof.json", changed)
        self.run_cli(compare_fitness, *fitness_args, error="kind and digest")
        self.write("checkpoint-replay/proof.json", proof)

        segmented = worker_archive(self.root / "segmented", self.installation, self.entry, self.prompt,
                                   seq=self.checkpoint_event_seq, stops=[])
        segment_pin = compare.sha(segmented.read_bytes())
        legacy_output = self.root / "segmented-replay"
        self.run_cli(compare, *common, "--segments", segmented, "--segments-sha256", segment_pin,
                     "--output", legacy_output)
        legacy_proof = self.read(legacy_output / "proof.json")
        self.assertEqual(legacy_proof["source"]["segmentManifestSha256"], segment_pin)
        legacy_rows = [protocol.document(line) for line in (legacy_output / "observations.jsonl").read_bytes().splitlines()]
        legacy_by_trial = {row["trial"]["id"]: row for row in legacy_rows}
        for trial in legacy_proof["trials"]:
            row = legacy_by_trial[trial["id"]]
            key = {k: v for k, v in row["trial"].items() if k != "id"}
            key.update(segmentManifestSha256=segment_pin, eventSeq=trial["eventSeq"], requestSha256=trial["requestSha256"])
            self.assertEqual(trial["id"], "replay-" + compare.sha(protocol.canonical(key)))
            self.assertEqual(row["source"]["sha256"], segment_pin)
        self.assertTrue(set(by_trial).isdisjoint(legacy_by_trial))
        self.run_cli(compare_fitness, "host", "--pack", self.pack_file, "--compare", "baseline", "candidate",
                     "--run", legacy_output)
        self.run_cli(compare_fitness, *fitness_args, "--run", legacy_output, error="different original Android checkpoint")

    def test_checkpoint_prompt_suffix_retains_its_original_receipt(self):
        common = self.source() + self.candidates(self.reference)
        suffix = self.root / "suffix.txt"
        suffix.write_bytes(b" Review the choice.")
        output = self.root / "variant"
        self.run_cli(compare, *common, *self.checkpoint_args(), "--output", output, "--prompt-suffix", suffix,
                     "--prompt-suffix-sha256", compare.sha(suffix.read_bytes()))
        proof = self.read(output / "proof.json")
        source = proof["source"]
        original = source["original"]["cases"]["case"]
        derived = source["cases"]["case"]
        self.assertEqual(proof["format"], "trollm.host-prompt-variant.v1")
        self.assertEqual(source["original"]["kind"], checkpoint.SOURCE_KIND)
        self.assertEqual(derived["originalRequestSha256"], original["requestSha256"])
        self.assertNotEqual(derived["derivedRequestSha256"], original["requestSha256"])
        for trial in proof["trials"]:
            self.assertEqual(trial["sourceEventSeq"], self.checkpoint_event_seq)
            self.assertEqual(trial["sourceEventSha256"], original["eventSha256"])
            self.assertEqual(trial["requestSha256"], derived["derivedRequestSha256"])

    def test_frozen_prepare_check_and_checkpoint_cli_precedence(self):
        stops = ["END", "CLOSE"]
        common = self.source(stops=stops)
        weights = self.root / "frozen.gguf"
        weights.write_bytes(b"GGUF-synthetic-frozen")
        pin = compare.sha(weights.read_bytes())
        descriptor = self.write("model.json", {"url": "urn:sha256:" + pin, "sha256": pin,
            "sizeBytes": weights.stat().st_size, "label": "Synthetic", "ctx": 256, "temperature": 0, "topP": 1})
        output = self.root / "frozen.json"
        flags = ["prepare", *common, *self.checkpoint_args(), "--model", descriptor, "--weights", weights]
        prepared = self.run_cli(frozen, *flags, "--output", output)
        self.assertTrue(prepared["originalRequestsVerified"])
        packed = self.read(output)
        self.assertEqual(prepared, self.run_cli(frozen, *flags, "--check", output))
        self.assertEqual(packed["cases"][0]["request"]["prompt"], self.prompt)
        self.assertEqual(packed["cases"][0]["request"]["stop"], stops)
        self.assertEqual(packed["cases"][0]["sourceEventSeq"], self.checkpoint_event_seq)
        self.assertEqual(packed["sourceSha256"], prepared["sourceSha256"])
        self.assertNotIn(self.reference, output.read_text())
        self.assertNotIn("Synthetic old reply", output.read_text())
        segmented = worker_archive(self.root / "frozen-segmented", self.installation, self.entry, self.prompt,
                                   seq=self.checkpoint_event_seq, stops=stops)
        segment_flags = ["prepare", *common, "--segments", segmented,
                         "--segments-sha256", compare.sha(segmented.read_bytes()), "--model", descriptor]
        segment_output = self.root / "frozen-segmented.json"
        self.run_cli(frozen, *segment_flags, "--output", segment_output)
        segment_pack = self.read(segment_output)
        self.assertEqual(segment_pack["cases"][0]["requestSha256"], packed["cases"][0]["requestSha256"])
        self.assertNotEqual(segment_pack["cases"][0]["sourceLinkSha256"], packed["cases"][0]["sourceLinkSha256"])
        self.run_cli(frozen, *segment_flags, "--check", output, error="Frozen file differs")
        # The exact external pin is required even when the checkpoint is otherwise usable.
        self.run_cli(frozen, "prepare", *common, "--model", descriptor, "--check", output,
                     "--checkpoint", self.checkpoint_file, error="(?i)(checkpoint|SHA-256)")
        for contradictory in ("--segments", "--worker-sources", "--journal", "--capture"):
            with self.subTest(flag=contradictory):
                self.run_cli(frozen, *flags, contradictory, self.checkpoint_file, "--check", output,
                             error="(?i)(choose|checkpoint|own case map)")

    def test_coder_checkpoints_keep_routed_and_calculator_contracts(self):
        grammar = 'root ::= "test"'
        calculator = {"kind": "tool", "server": "local", "tool": "calculate",
                      "args": {"operation": "add", "left": "2", "right": "3"}}
        route = {"kind": "route", "route": "done"}
        classifier = self.executable("classifier", """
import json, sys
frame = json.load(sys.stdin)
reply = json.loads(frame["reply"].removeprefix("<tool_call>").removesuffix("</tool_call>"))
if frame["mode"] == "flow-route":
    assert frame["routes"] == ["done"] and reply["server"] == "flow" and reply["tool"] == "choose"
    print(json.dumps(dict(kind="route", route=reply["args"]["route"])))
else:
    assert frame["mode"] == "calculate" and reply["server"] == "local" and reply["tool"] == "calculate"
    print(json.dumps(dict(kind="tool", **reply)))
""")
        for mode, label, envelope, bundle_options in (
            ("calculate", calculator, {k: v for k, v in calculator.items() if k != "kind"}, {"calculator": True}),
            ("flow-route", route, {"server": "flow", "tool": "choose", "args": {"route": "done"}},
             {"routed": "flow-route"}),
        ):
            with self.subTest(mode=mode):
                common = self.source(name=mode, slot="coder", label=label, grammar=grammar, **bundle_options)
                reply = "<tool_call>" + protocol.canonical(envelope).decode() + "</tool_call>"
                output = self.root / (mode + "-replay")
                summary = self.run_cli(coder, *common, *self.checkpoint_args(), "--output", output,
                                       "--classifier", classifier, "--classifier-sha256", compare.sha(classifier.read_bytes()),
                                       *self.candidates(reply, "-" + mode, grammar, coder_probe=True))
                self.assertEqual(summary["selectedCases"], 1)
                self.assertTrue(all(item["exact"] == 1 for item in summary["candidates"].values()))
                proof = self.read(output / "proof.json")
                self.assertEqual(proof["source"]["kind"], checkpoint.SOURCE_KIND)
                self.assertEqual(proof["toolDispatches"], 0)
                for trial in proof["trials"]:
                    self.assertEqual(trial["contract"]["mode"], mode)
                    self.assertEqual(trial["outcome"], label)
                    self.assertNotIn("sourceSegmentManifestSha256", trial)
                    self.assertEqual(trial["checkpointSha256"], proof["source"]["checkpointSha256"])
                    self.assertEqual(trial["sourceEventSha256"], proof["source"]["cases"]["case"]["eventSha256"])
                    fields = ("candidate", "caseId", "eventSeq", "modelSha256", "settingsSha256", "runtimeRevision",
                              "requestSha256", "checkpointSha256", "checkpointCaseSha256", "sourceEventSha256",
                              "casePackSha256", "classifierSha256", "driverSha256", "flowSha256", "repeat",
                              "contractSha256", "engine")
                    self.assertEqual(trial["id"], "coder-" + compare.sha(protocol.canonical({k: trial[k] for k in fields})))
