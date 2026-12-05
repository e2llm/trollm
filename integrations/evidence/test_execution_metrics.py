import copy
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import warnings
import zipfile

import execution_metrics as metrics


ROOT = Path(__file__).resolve().parents[2]
SHARED_FIXTURE = ROOT / "apps/desktop/server/tests/fixtures/execution-metrics-v1.json"
RUN = "fictional-run-22"
FLOW = "a" * 64
CONTEXT = {"epoch": "fictional-epoch", "attempt": 1}
CALL = {**CONTEXT, "call": 1}
TOOL = {"node": "private-node", "taskRef": "private-task", "server": "private-endpoint", "tool": "private-tool"}
ARGUMENTS = "c" * 64
PRIVATE = "PRIVATE_AUTHORED_AND_OBSERVED_TEXT"


def event(seq, kind, **fields):
    return {"seq": seq, "ts": seq, "type": kind, "runId": RUN, **fields}


def journal(*rows):
    return b"".join(json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n" for row in rows)


def fixture_journals():
    return (
        journal(
            event(1, "run_started", plan="private-flow", sha256=FLOW),
            event(2, "plan_loaded", plan="private-child", sha256="d" * 64),
            event(4, "direct_tool_step", attemptContext=CONTEXT),
            event(5, "model_call", attemptContext=CONTEXT, modelCallOrdinal=1, failed=True,
                  diagnostics={"preparationAsync": True}, ms=0, prompt=PRIVATE,
                  modelIo={"format": "trollm.model-io.v1", "firstSampledTokenMs": 0}),
            event(6, "tool_call_intent", **TOOL, callContext=CALL, argsSha256=ARGUMENTS),
            event(7, "tool_call_result", **TOOL, callContext=CALL, argsHash=ARGUMENTS,
                  intentSeq=6, ms=0, raw=PRIVATE),
            event(8, "tool_call_intent", **TOOL, callContext={**CALL, "call": 2}, argsSha256=ARGUMENTS),
            event(9, "run_ended", outcome="partial", attemptContext=CONTEXT,
                  measurement={"activeObservedNs": 21, "boundarySnapshotIncluded": False}, reason=PRIVATE),
        ),
        journal(
            event(2, "response_size", stage="raw_payload", call_context=CALL,
                  compact_json_utf8_bytes=21, endpoint=PRIVATE),
            event(3, "response_size", stage="gateway_result", call_context=CALL,
                  compact_json_utf8_bytes=10, timings={"elapsedMs": 0}),
            event(4, "response_size", stage="unknown-private-stage", call_context=CALL),
        ),
    )


class ExecutionMetricsTest(unittest.TestCase):
    def setUp(self):
        self.work = TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.main_path = self.root / "events.jsonl"
        self.proxy_path = self.root / "proxy.events.jsonl"

    def build(self, main, proxy=None):
        self.main_path.write_bytes(main)
        if proxy is None:
            return metrics.build(self.main_path)
        self.proxy_path.write_bytes(proxy)
        return metrics.build(self.main_path, self.proxy_path)

    def archive(self, *members):
        path = self.root / "run.zip"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, value in members:
                archive.writestr(name, value)
        return path

    def test_shared_fixture_and_projection(self):
        main, proxy = fixture_journals()
        report = self.build(main, proxy)
        self.assertEqual(metrics.check_wire(SHARED_FIXTURE.read_bytes()), report)
        tags, values = metrics.metrics_and_pins(report)
        self.assertEqual(tags, {
            "trollm.measurement_source": "operator-supplied-execution-journals",
            "trollm.execution_sha256": hashlib.sha256(metrics.FORMAT.encode() + b"\0" + RUN.encode()).hexdigest(),
            "trollm.main_sha256": hashlib.sha256(main).hexdigest(),
            "trollm.proxy_sha256": hashlib.sha256(proxy).hexdigest(),
            "trollm.flow_sha256": FLOW,
            "trollm.execution_outcome": "partial",
        })
        expected = {
            "execution.main.sequenceDiscontinuities": 1,
            "execution.proxy.sequenceDiscontinuities": 1,
            "execution.counts.modelCalls": 1,
            "execution.counts.modelFailures": 1,
            "execution.counts.asyncPreparationModelCalls": 1,
            "execution.counts.directToolSteps": 1,
            "execution.counts.partialAttemptMeasurements": 1,
            "execution.attempt.activeObservedNs.sum": 21,
            "execution.attempt.activeNs.unknown": 1,
            "execution.attempt.attemptInclusiveNs.unknown": 1,
            "execution.counts.unknownSizeStages": 1,
            "execution.model.firstSampledTokenMs.sum": 0,
            "execution.tool.ms.sum": 0,
            "execution.tool.ms.zero": 1,
            "execution.tool.ms.unknown": 0,
            "execution.model.tokensIn.unknown": 1,
            "execution.gateway.elapsedMs.sum": 0,
            "execution.mutations.intentRecords": 2,
            "execution.mutations.linkedResultRecords": 1,
            "execution.mutations.withoutLinkedResult": 1,
        }
        for key, value in expected.items():
            self.assertEqual(values[key], value, key)
        self.assertNotIn("execution.model.tokensIn.sum", values)
        self.assertNotIn("execution.proxySize.raw_page.sum", values)
        self.assertNotIn("execution.attempt.activeNs.sum", values)
        data = json.dumps([report, tags, values])
        for private in (RUN, PRIVATE, "private-endpoint", "private-flow", "unknown-private-stage", ARGUMENTS):
            self.assertNotIn(private, data)

    def test_published_archives_match_journals_and_historical_summaries(self):
        for device, model_calls, tool_calls in (("a04e", 578, 537), ("s21", 562, 522)):
            with self.subTest(device=device):
                directory = ROOT / "examples" / "run-342" / device
                path = directory / "run-evidence.zip"
                report = metrics.build_archive(path)
                with zipfile.ZipFile(path) as archive:
                    main, proxy = (archive.read(next(member for member in archive.namelist() if member.endswith("/" + name)))
                                   for name in metrics.JOURNAL_FILENAMES)
                self.assertEqual(report, self.build(main, proxy))
                self.assertEqual(report["summary"], json.loads((directory / "metrics.json").read_bytes()))
                self.assertEqual(report["summary"]["counts"]["modelCalls"], model_calls)
                self.assertEqual(report["summary"]["counts"]["toolCalls"], tool_calls)
                self.assertEqual(report["mutations"], {"intentRecords": 8, "linkedResultRecords": 8})

    def test_terminal_restarts_flow_fallback_and_no_model_direct_run(self):
        for native, normalized in (("succeeded", "succeeded"), ("cancelled", "cancelled"), ("private-stop", "other")):
            with self.subTest(native=native):
                rows = journal(event(1, "run_started", plan="main"),
                               event(2, "run_started", plan="main"),
                               event(3, "plan_loaded", plan="main", sha256=FLOW),
                               event(4, "direct_tool_step", attemptContext=CONTEXT),
                               event(5, "direct_tool_step", attemptContext=CONTEXT),
                               event(6, "error", phase="tool_call", ms=0),
                               event(7, "run_ended", outcome=native))
                report = self.build(rows.rstrip(b"\n"))
                counts = report["summary"]["counts"]
                self.assertEqual(report["outcome"], normalized)
                self.assertEqual(report["flowSha256"], FLOW)
                self.assertIsNone(report["proxy"])
                self.assertEqual((counts["modelCalls"], counts["toolCalls"], counts["toolFailures"]), (0, 1, 1))
                self.assertEqual((counts["directToolSteps"], counts["duplicateDirectToolSteps"]), (1, 1))
                self.assertEqual(report["mutations"], {"intentRecords": 0, "linkedResultRecords": 0})
                self.assertNotIn("firstSampledTokenMs", report["summary"]["model"])

    def test_omitted_and_empty_proxy_have_distinct_receipts(self):
        main = journal(event(1, "run_started"), event(2, "run_ended", outcome="failed"))
        omitted = self.build(main)
        empty = self.build(main, b"")
        self.assertIsNone(omitted["flowSha256"])
        self.assertIsNone(omitted["proxy"])
        self.assertEqual(omitted["summary"], empty["summary"])
        self.assertEqual(omitted["executionSha256"], empty["executionSha256"])
        self.assertEqual(empty["proxy"], dict(sha256=hashlib.sha256(b"").hexdigest(), records=0,
                                              firstSeq=None, lastSeq=None, sequenceDiscontinuities=0))
        tags, values = metrics.metrics_and_pins(empty)
        self.assertIn("trollm.proxy_sha256", tags)
        self.assertEqual(values["execution.proxy.records"], 0)
        self.assertNotIn("execution.proxy.firstSeq", values)

    def test_journal_rejections(self):
        start = event(1, "run_started", plan="root", sha256=FLOW)
        end = event(4, "run_ended", outcome="succeeded")
        cases = (
            (b"", None),
            (journal(start, event(4, "paused")), None),
            (journal(end, start), None),
            (journal(start, end, event(5, "paused")), None),
            (journal(start, {**end, "outcome": True}), None),
            (journal(start, {**end, "seq": 1}), None),
            (journal(start, {**end, "seq": 2**53}), None),
            (journal(start, {**end, "runId": "other-run"}), None),
            (journal({**start, "runId": "bad\nrun"}, end), None),
            (journal(start, event(2, "run_started", plan="different"), end), None),
            (journal(start, event(2, "plan_loaded", plan="root", sha256="b" * 64), end), None),
            (journal(start, event(2, "model_call", modelCallOrdinal=True), end), None),
            (journal(start, event(2, "model_call", attemptContext={**CONTEXT, "attempt": 0}), end), None),
            (journal(start, event(2, "cache_hit", **TOOL), end), None),
            (journal(start, event(2, "response_size"), end), None),
            (journal(start) + b'{"type":"run_ended","type":"run_ended"}', None),
            (journal(start, end) + b'{"type":', None),
            (journal(start, end), journal(start, end)),
            (journal(start, end), journal(event(1, "response_size", attemptContext=CONTEXT))),
            (journal(start, end), journal(event(1, "response_size", runId="other-run"))),
            (journal(start, end), journal(event(1, "response_size"), event(1, "response_size"))),
        )
        for idx, (main, proxy) in enumerate(cases):
            with self.subTest(case=idx), self.assertRaises(metrics.protocol.EvidenceError):
                self.build(main, proxy)

    def test_mutation_associations_require_exact_native_references(self):
        intent = event(2, "tool_call_intent", **TOOL, callContext=CALL, argsSha256=ARGUMENTS)
        result = event(3, "tool_call_result", **TOOL, callContext=CALL, argsHash=ARGUMENTS, intentSeq=2)
        start, end = event(1, "run_started"), event(5, "run_ended", outcome="failed")
        for key, value in (("intentSeq", 1), ("node", "other"), ("taskRef", "other"),
                           ("server", "other"), ("tool", "other"), ("argsHash", FLOW),
                           ("callContext", {**CALL, "call": 2})):
            with self.subTest(key=key):
                report = self.build(journal(start, intent, {**result, key: value}, end))
                self.assertEqual(report["mutations"], {"intentRecords": 1, "linkedResultRecords": 0})
        with self.assertRaisesRegex(metrics.protocol.EvidenceError, "Ambiguous mutation"):
            self.build(journal(start, intent, result, {**result, "seq": 4}, end))

    def test_duplicate_results_can_link_even_when_deduplication_keeps_an_error(self):
        intent = event(2, "tool_call_intent", **TOOL, callContext=CALL, argsSha256=ARGUMENTS)
        result = event(6, "tool_call_result", **TOOL, callContext=CALL, argsHash=ARGUMENTS, intentSeq=2)
        report = self.build(journal(
            event(1, "run_started"), intent, {**intent, "seq": 3}, {**intent, "seq": 4, "callContext": None},
            event(5, "error", **TOOL, callContext=CALL, phase="tool_call"),
            result, {**result, "seq": 7, "intentSeq": 3}, event(8, "run_ended", outcome="partial"),
        ))
        counts = report["summary"]["counts"]
        self.assertEqual((counts["toolIntents"], counts["unknownToolIntentIdentity"]), (1, 1))
        self.assertEqual((counts["toolCalls"], counts["toolFailures"], counts["duplicateToolCalls"]), (1, 1, 2))
        self.assertEqual(report["mutations"], {"intentRecords": 3, "linkedResultRecords": 2})

    def test_explicit_partial_measurements_reject_full_duration_values(self):
        start = event(1, "run_started")
        for key in ("activeNs", "attemptInclusiveNs"):
            with self.subTest(key=key):
                end = event(2, "run_ended", outcome="partial")

                with self.assertRaisesRegex(metrics.protocol.EvidenceError, "Partial attempts"):
                    self.build(journal(start, {**end, "measurement": {"boundarySnapshotIncluded": False, key: 0}}))
                explicit_unknown = self.build(journal(
                    start, {**end, "measurement": {"boundarySnapshotIncluded": False, key: None}},
                ))
                legacy_zero = self.build(journal(start, {**end, "measurement": {key: 0}}))
                self.assertEqual(explicit_unknown["summary"]["attempt"][key]["unknown"], 1)
                self.assertEqual(legacy_zero["summary"]["attempt"][key]["zero"], 1)

    def test_only_stable_distinct_regular_files(self):
        main, proxy = fixture_journals()
        self.main_path.write_bytes(main)
        self.proxy_path.hardlink_to(self.main_path)
        with self.assertRaisesRegex(metrics.protocol.EvidenceError, "Duplicate"):
            metrics.build(self.main_path, self.proxy_path)
        self.proxy_path.unlink()
        self.proxy_path.symlink_to(self.main_path)
        with self.assertRaises(OSError):
            metrics.build(self.main_path, self.proxy_path)

        summarize = metrics.run_metrics.summarize

        def change_during_read(journals):
            result = summarize(journals)
            self.main_path.write_bytes(main + proxy)
            return result

        with patch.object(metrics.run_metrics, "summarize", change_during_read):
            with self.assertRaisesRegex(metrics.protocol.EvidenceError, "changed during export"):
                metrics.build(self.main_path)

    def test_zip_scope_and_hostile_members(self):
        main, proxy = fixture_journals()
        siblings = (("run/events.jsonl", main), ("run/proxy.events.jsonl", proxy))
        self.assertEqual(metrics.build_archive(self.archive(*siblings, ("../ignored.json", PRIVATE))),
                         self.build(main, proxy))
        self.assertEqual(metrics.build_archive(self.archive(("events.jsonl", main))), self.build(main))
        symlink = zipfile.ZipInfo("run/events.jsonl")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = (
            siblings + (("other/events.jsonl", main),),
            siblings + (("other/proxy.events.jsonl", proxy),),
            (siblings[0], ("other/proxy.events.jsonl", proxy)),
            (("../events.jsonl", main),),
            (("run\\events.jsonl", main),),
            (("run//events.jsonl", main),),
            (("run/events.jsonl/", main),),
            ((symlink, main),),
            (siblings[1],),
        )
        for idx, members in enumerate(cases):
            with self.subTest(case=idx), self.assertRaises(metrics.protocol.EvidenceError):
                metrics.build_archive(self.archive(*members))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            path = self.archive(*siblings, siblings[0])
        with self.assertRaises(metrics.protocol.EvidenceError):
            metrics.build_archive(path)
        path = self.archive(*siblings)
        with patch.object(metrics.run_evidence, "MAX_JOURNAL", len(main) - 1):
            with self.assertRaises(metrics.protocol.EvidenceError):
                metrics.build_archive(path)

    def test_zip_index_limits_apply_before_allocating_members(self):
        main, proxy = fixture_journals()
        path = self.archive(("run/events.jsonl", main), ("run/proxy.events.jsonl", proxy))
        for limit, value in (("MAX_ARCHIVE_MEMBERS", 1), ("MAX_DIRECTORY", 46)):
            with self.subTest(limit=limit), patch.object(metrics, limit, value), \
                    patch.object(metrics.zipfile, "ZipFile", side_effect=AssertionError("index allocated")), \
                    self.assertRaises(metrics.protocol.EvidenceError):
                metrics.build_archive(path)

    def test_wire_bounds_and_closed_coverage(self):
        main = journal(event(1, "run_started"), event(2, "model_call", ms=2**53 - 1),
                       event(3, "run_ended", outcome="succeeded"))
        report = self.build(main)
        raw = metrics.protocol.canonical(report)
        self.assertEqual(metrics.check_wire(raw), report)
        self.assertEqual(metrics.check_wire(raw.ljust(metrics.MAX_BYTES)), report)
        for invalid in (raw.ljust(metrics.MAX_BYTES + 1),
                        raw.replace(b'"records":3', b'"records":3,"records":3', 1),
                        raw.replace(b':0', b':-0', 1), raw.replace(b':0', b':0.0', 1),
                        raw.replace(b':0', b':true', 1), raw.replace(b':0', b':NaN', 1),
                        raw.replace(b'9007199254740991', b'9007199254740992', 1)):
            self.assertNotEqual(invalid, raw)
            with self.assertRaises(metrics.protocol.EvidenceError):
                metrics.check_wire(invalid)
        for group, update in (
            (("summary", "counts"), {"unexpected": 3}),
            (("summary", "counts"), {"directToolSteps": 1}),
            (("summary", "counts"), {"records": 2}),
            (("summary", "counts"), {"toolFailures": 1}),
            (("summary", "model", "ms"), {"known": 0}),
            (("summary", "model", "ms"), {"unknown": 1}),
            (("summary", "model", "ms"), {"sum": 17}),
            (("summary", "model", "tokensIn"), {"sum": 17}),
            (("mutations",), {"linkedResultRecords": 1}),
            (("main",), {"sequenceDiscontinuities": 1}),
        ):
            altered = copy.deepcopy(report)
            row = altered
            for field in group:
                row = row[field]
            row.update(update)
            with self.subTest(group=group, update=update), self.assertRaises(metrics.protocol.EvidenceError):
                metrics.metrics_and_pins(altered)

    def test_wire_rejects_impossible_raw_record_coverage(self):
        report = metrics.check_wire(SHARED_FIXTURE.read_bytes())
        cases = (
            ({"unknownToolIntentIdentity": 1}, {}),
            ({"incompleteToolCalls": 0, "mainCallsWithoutProxy": 0}, {}),
            ({}, {"linkedResultRecords": 2}),
            ({"toolFailures": 1}, {}),
            ({"unknownAttemptIdentity": 1, "attempts": 0, "duplicateAttemptMeasurements": 1}, {}),
            ({"unknownAttemptIdentity": 1, "attempts": 0, "unknownModelIdentity": 1}, {}),
            ({"unknownAttemptIdentity": 1, "attempts": 0, "unknownDirectIdentity": 1}, {}),
            ({"unknownModelIdentity": 1, "duplicateModelCalls": 1}, {}),
            ({"unknownToolIdentity": 1, "duplicateToolCalls": 1, "incompleteToolCalls": 2},
             {"linkedResultRecords": 0}),
            ({"unknownDirectIdentity": 1, "duplicateDirectToolSteps": 1}, {}),
            ({"duplicateModelCalls": 2}, {}),
            ({"duplicateAttemptMeasurements": 2}, {}),
        )
        for counts, mutations in cases:
            value = copy.deepcopy(report)
            value["summary"]["counts"].update(counts)
            value["mutations"].update(mutations)
            with self.subTest(counts=counts, mutations=mutations), self.assertRaises(metrics.protocol.EvidenceError):
                metrics.check_wire(metrics.protocol.canonical(value))
        for key in ("activeNs", "attemptInclusiveNs"):
            value = copy.deepcopy(report)
            value["summary"]["attempt"][key] = dict(known=1, unknown=0, zero=1, sum=0, min=0, max=0)
            with self.subTest(key=key), self.assertRaisesRegex(metrics.protocol.EvidenceError, "Partial attempts"):
                metrics.check_wire(metrics.protocol.canonical(value))

    def test_cli_creates_private_output_and_prints_receipt_only(self):
        main, proxy = fixture_journals()
        self.main_path.write_bytes(main)
        self.proxy_path.write_bytes(proxy)
        output = self.root / "review.json"

        def cli(*args):
            return subprocess.run([sys.executable, str(Path(metrics.__file__)), *map(str, args),
                                   "--output", str(output)], capture_output=True)

        missing = cli(self.root / PRIVATE)
        self.assertNotEqual(missing.returncode, 0)
        self.assertNotIn(PRIVATE.encode(), missing.stderr)
        self.assertFalse(output.exists())
        result = cli(self.main_path, "--proxy", self.proxy_path)
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = output.read_bytes()
        self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
        self.assertEqual(json.loads(result.stdout), {"sha256": hashlib.sha256(raw).hexdigest(), "records": 11})
        self.assertEqual(metrics.check_wire(raw), self.build(main, proxy))
        self.assertNotEqual(cli(self.main_path).returncode, 0)
        self.assertEqual(output.read_bytes(), raw)
        output.unlink()
        path = self.archive(("r/events.jsonl", main), ("r/proxy.events.jsonl", proxy))
        self.assertNotEqual(cli("--archive", path, "--proxy", self.proxy_path).returncode, 0)
        self.assertFalse(output.exists())
        result = cli("--archive", path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
