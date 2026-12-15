"""Synthetic only: timestamps, digests, tokens and sensor values are invented."""

import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

if __package__:
    from .android_perfetto import TraceError, run_trace_query
    from . import hardware_timeline as hardware
else:
    from android_perfetto import TraceError, run_trace_query
    import hardware_timeline as hardware


S = 1_000_000_000
RUN = "10000000-0000-4000-8000-000000000000"
WORKER = "20000000-0000-4000-8000-000000000000"
EPOCH = "30000000-0000-4000-8000-000000000000"


def record(kind, edge, ts, attempt=None, ordinal=None, frames=None, slot=None, **extra):
    row = {"type": "boundary", "kind": kind, "edge": edge, "timestampNs": ts, **extra}
    if attempt is not None:
        row.update(epoch=EPOCH, plan="subflow", node="repeated", task="summarize",
                   frames=frames or [1, 2], attempt=attempt)
    if ordinal is not None:
        row["ordinal"] = ordinal
    if slot is not None:
        row["slot"] = slot
    return row


def poll(ts, temperature=None, status=None, **extra):
    readings = []
    for metric, value, source, unit in (
        ("battery_temperature", temperature, "BatteryManager.EXTRA_TEMPERATURE", "0.1 degC"),
        ("thermal_status", status, "PowerManager.currentThermalStatus", "ordinal"),
    ):
        if value is not None:
            readings.append({"metric": metric, "value": value, "source": source, "unit": unit,
                             "observedAtNs": ts, "readStartedNs": ts - 1})
    return {"type": "poll", "startedNs": ts - 1, "readings": readings, **extra}


def raw_fixture(complete=True, worker=WORKER):
    rows = [
        {"type": "header", "format": hardware.FORMAT, "runId": RUN, "workerId": worker,
         "clock": "boottime_ns", "resolutionNs": 1, "captureStartedNs": S,
         "nominalPollNs": S, "headroomPollNs": 10 * S, "pollLimit": 3600, "boundaryLimit": 8192,
         "byteLimit": hardware.FILE_BYTES},
        poll(2 * S, 275, 0, wallMs=9_000),
        record("node", "start", 2 * S + 1, 1, frames=[1]),
        record("node", "end", 2 * S + 2, 1, frames=[1]),
        record("node", "start", 2 * S + 3, 2),
        record("tool", "start", 2 * S + 4, 2, 1),
        record("tool", "end", 2 * S + 20, 2, 1, returned=False),
        record("node", "end", 2 * S + 21, 2),
        record("node", "start", 2 * S + 22, 3),
        record("tool", "start", 2 * S + 23, 3, 1),
        record("tool", "end", 2 * S + 50, 3, 1, returned=True),
        record("load", "start", 2 * S + 51, slot="reasoner"),
        record("model", "start", 3 * S, 3, 1, slot="coder"),
        poll(3 * S, 275, 0, wallMs=8_000),  # Simulated UTC clock correction.
        record("load", "end", 4 * S, slot="reasoner", tracePreparationId="d" * 32),
        record("model", "end", 5 * S, 3, 1, slot="coder", journalSeq=22,
               verifiedWeightSha256="a" * 64, tokensOut=12, traceCallId="c" * 32),
        poll(5 * S, 281, 1),
        record("node", "end", 5 * S + 1, 3),
        record("node", "start", 5 * S + 2, 4, frames=[1, 4]),
        record("node", "end", 5 * S + 3, 4, frames=[1, 4]),
        record("model", "start", 5 * S + 5, 5, 1, frames=[1, 4], slot="coder"),
        poll(12 * S, 284, None),
    ]
    if complete:
        rows.append({"type": "end", "captureEndedNs": 13 * S, "droppedPolls": 120,
                     "droppedBoundaries": 1})
    return b"".join((json.dumps(row) + "\n").encode() for row in rows)


def v2_rows():
    header = json.loads(raw_fixture().splitlines()[0])
    header.update(format=hardware.TRACE_FORMAT, workerIndex=2, bootId="b" * 64,
                  wallTimeMs=2_000_000, clockSampleNs=S, clockUncertaintyNs=1_000_001,
                  resumed=True, flowSha256="c" * 64, boundaryLimit=262144,
                  pollLimit=24000, byteLimit=hardware.TRACE_BYTES)
    phase = {"track": "model_phase", "label": "Prefill", "parentId": 1, "spanId": 2}
    return [
        header,
        record("model", "start", S + 10, 2, 1, slot="coder", spanId=1, retry=1, itemIndex=2),
        record("phase", "start", S + 30, **phase),
        record("instant", "instant", S + 35, track="journal", label="transition",
               journalSeq=3, parentId=2, origin="direct", route="onVerified", target="later",
               text="do not export content", args={"url": "https://example.invalid/private"}),
        record("phase", "end", S + 50, **phase),
        record("model", "end", S + 60, 2, 1, slot="coder", spanId=1, retry=1, itemIndex=2, tokensOut=3),
        record("verify", "start", S + 70, slot="reasoner", spanId=3),
        record("verify", "end", S + 71, slot="reasoner", spanId=3, returned=False),
        record("verify", "start", S + 80, slot="reasoner", spanId=4),
        record("verify", "end", S + 81, slot="reasoner", spanId=4, returned=True),
        {"type": "gap", "timestampNs": S + 99, "droppedPolls": 1, "droppedBoundaries": 1},
        {"type": "poll", "startedNs": S + 32, "readings": [
            {"metric": "linux_process_rss", "value": 3860, "source": "proc.self.status.VmRSS",
             "unit": "KiB", "observedAtNs": S + 44, "readStartedNs": S + 33},
        ]},
        {"type": "end", "captureEndedNs": S + 120, "droppedPolls": 10, "droppedBoundaries": 1,
         "clockSampleNs": S + 115, "clockUncertaintyNs": 1_000_100, "wallTimeMs": 1_000_000},
    ]


def encoded(rows):
    return b"".join((json.dumps(row) + "\n").encode() for row in rows)


class HardwareTimelineTests(unittest.TestCase):
    def test_v2_preserves_actual_phase_times_retains_instant_and_distinguishes_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "worker.jsonl", root / "out"
            source.write_bytes(encoded(v2_rows()))
            self.assertEqual(hardware.main([str(source), str(output), "--model-interval", "1"]), 0)
            capture = json.loads((output / "capture.json").read_bytes())
            self.assertTrue(capture["closed"])
            self.assertFalse(capture["coverageComplete"])
            self.assertEqual(capture["incompleteIntervals"], 0)
            self.assertEqual(capture["captureGaps"][0]["timestampNs"], S + 99)
            self.assertEqual(capture["endClock"]["wallTimeMs"], 1_000_000)
            self.assertEqual(capture["readingCounts"], {"linux_process_rss": 1})
            with (output / "intervals.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([r["spanId"] for r in rows if r["kind"] == "verify"], ["3", "4"])
            self.assertEqual((rows[0]["itemIndex"], rows[0]["retry"]), ("2", "1"))
            self.assertEqual((rows[1]["label"], rows[1]["durationNs"]), ("Prefill", "20"))
            self.assertEqual((rows[2]["status"], rows[2]["journalSeq"]), ("instant", "3"))
            self.assertEqual((rows[2]["origin"], rows[2]["target"]), ("direct", "later"))
            for path in output.iterdir():
                self.assertNotIn(b"do not export content", path.read_bytes())
                self.assertNotIn(b"example.invalid", path.read_bytes())
            processor = os.environ.get("TROLLM_TRACE_PROCESSOR")
            if processor:
                slices = self.query(processor, output, """
                    SELECT ts, dur, name FROM slice
                    WHERE name IN ('Prefill', 'transition', 'Capture loss') ORDER BY ts
                """)
                self.assertEqual([(int(r["ts"]), int(r["dur"]), r["name"]) for r in slices],
                                 [(S+30, 20, "Prefill"), (S+35, 0, "transition"), (S+99, 0, "Capture loss")])
                self.assertEqual(self.query(processor, output, "SELECT COUNT(*) AS links FROM flow"),
                                 [{"links": "2"}])

    def test_duplicate_ids_changed_identity_and_mismatched_timestamps_are_refused(self):
        for change in ({"timestampNs": S - 1}, {"label": "Different"}, {"edge": "start"}):
            rows = v2_rows()
            rows[4].update(change)
            with self.subTest(change=change), self.assertRaises(TraceError):
                hardware.load(encoded(rows))

    def test_v2_interrupted_capture_preserves_open_spans_and_instant_events(self):
        metadata, _, _, intervals = hardware.load(encoded(v2_rows()[:4]) + b'{"partial":')
        self.assertFalse(metadata["closed"])
        self.assertFalse(metadata["coverageComplete"])
        self.assertIsNone(metadata["droppedBoundaries"])
        self.assertEqual(metadata["incompleteIntervals"], 2)
        self.assertEqual(intervals[-1]["status"], "instant")

    def test_v1_sequential_lazy_preparation_retries(self):
        header = json.loads(raw_fixture().splitlines()[0])
        rows = [header]
        for at in (S + 10, S + 12):
            rows.append(record("load", "start", at, slot="coder"))
            rows.append(record("load", "end", at + 1, slot="coder"))
        _, _, _, intervals = hardware.load(encoded(rows))
        self.assertEqual([row["durationNs"] for row in intervals], [1, 1])

    def test_half_open_selection_reports_thermal_lag_gaps_and_overlap(self):
        capture, polls, readings, intervals = hardware.load(raw_fixture())
        self.assertEqual(capture["polls"], 4)
        self.assertEqual(capture["droppedPolls"], 120)
        self.assertEqual(capture["incompleteIntervals"], 1)
        self.assertEqual(capture["pollGaps"][-1], {"startNs": 5 * S - 1, "endNs": 12 * S - 1})
        self.assertFalse(any("wallMs" in row for row in readings))
        tool_attempts = [row for row in intervals if row["kind"] == "tool"]
        self.assertEqual([row["observations"] for row in tool_attempts], [0, 0])
        self.assertEqual([row["attempt"] for row in tool_attempts], [2, 3])
        selected = next(row for row in intervals if row.get("endJournalSeq") == 22)
        self.assertEqual(selected["observations"], 2)
        report = hardware.selection(capture, polls, readings, intervals, selected["intervalId"], 8 * S)
        self.assertEqual(report["model"]["verifiedWeightSha256"], "a" * 64)
        self.assertEqual(report["model"]["tokensOut"], 12)
        during = [row["value"] for row in report["during"]["readings"] if row["metric"] == "battery_temperature"]
        recovery = [row["value"] for row in report["recovery"]["readings"] if row["metric"] == "battery_temperature"]
        self.assertEqual(during, [275])
        self.assertEqual(recovery, [281, 284])
        self.assertEqual(len(report["overlappingCompleteIntervals"]), 2)

    def test_interrupted_worker_remains_incomplete_and_restart_has_own_clock(self):
        interrupted, _, _, intervals = hardware.load(raw_fixture(False) + b'{"type":')
        resumed_id = "40000000-0000-4000-8000-000000000000"
        resumed, _, _, _ = hardware.load(raw_fixture(worker=resumed_id))
        self.assertEqual(resumed["runId"], interrupted["runId"])
        self.assertNotEqual(resumed["workerId"], interrupted["workerId"])
        self.assertIsNone(interrupted["droppedPolls"])
        self.assertIsNone(interrupted["captureEndedNs"])
        self.assertEqual(intervals[-1]["status"], "missing_end")
        self.assertIsNone(intervals[-1]["endNs"])
        with self.assertRaises(TraceError):
            hardware.load(raw_fixture() + raw_fixture(worker=resumed_id))

    def test_export_and_perfetto_counter_matches_long_form_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "synthetic.jsonl", root / "output"
            source.write_bytes(raw_fixture())
            _, _, _, intervals = hardware.load(source.read_bytes())
            model = next(row for row in intervals if row.get("endJournalSeq") == 22)
            self.assertEqual(hardware.main([str(source), str(output), "--model-interval", str(model["intervalId"])]), 0)
            with (output / "observations.csv").open() as stream:
                csv_rows = list(csv.DictReader(stream))
            with (output / "intervals.csv").open() as stream:
                csv_intervals = list(csv.DictReader(stream))
            self.assertEqual(len(csv_rows), 7)
            self.assertEqual(csv_intervals[-1]["endNs"], "")
            self.assertTrue((output / "timeline.pftrace").stat().st_size > 0)
            selected = json.loads((output / "selection.json").read_bytes())
            expected = [(int(row["timestampNs"]), float(row["value"])) for row in csv_rows
                        if row["metric"] == "battery_temperature"]
            processor = os.environ.get("TROLLM_TRACE_PROCESSOR")
            if not processor:
                return
            actual = self.query(processor, output, """
                SELECT c.ts, c.value FROM counter c JOIN counter_track t ON c.track_id = t.id
                WHERE t.name GLOB 'battery temperature*' ORDER BY c.ts
            """)
            self.assertEqual([(int(row["ts"]), float(row["value"])) for row in actual], expected)
            actual = self.query(processor, output, """
                SELECT s.ts AS start, s.dur AS duration, c.value
                FROM slice s JOIN counter c ON c.ts >= s.ts AND c.ts < s.ts + s.dur
                JOIN counter_track t ON c.track_id = t.id
                WHERE s.name = 'model repeated coder #%d' AND t.name GLOB 'battery temperature*'
            """ % model["intervalId"])
            self.assertEqual([(int(row["start"]), int(row["duration"]), float(row["value"])) for row in actual],
                             [(model["startNs"], model["durationNs"], selected["during"]["readings"][0]["value"])])
            unfinished = intervals[-1]["intervalId"]
            omitted = self.query(processor, output, f"SELECT dur FROM slice WHERE name = 'model repeated coder #{unfinished}'")
            self.assertEqual(omitted[0]["dur"], "-1")

    @staticmethod
    def query(processor, output, sql):
        raw = run_trace_query(Path(processor), output / "timeline.pftrace", sql)
        return list(csv.DictReader(io.StringIO(raw.decode())))


if __name__ == "__main__":
    unittest.main()
