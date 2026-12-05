import copy
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import android_perfetto as perfetto
import phase_metrics as phase
import protocol
from test_android_perfetto import (checkpoint, event_bundle, marker, process_threads,
                                  rail_packet, switch)


FIXTURE = (Path(__file__).resolve().parents[2] / "apps" / "desktop" / "server"
           / "tests" / "fixtures" / "android-phase-metrics-v1.json")
MAX_EXACT = (1 << 53) - 1


def build(report, *, receipt_seq=None, name=None, cpu=True, rail=True):
    return phase.build(report, receipt_seq=receipt_seq, phase=name, cpu_scheduling=cpu, rail_energy=rail)


def analysis():
    return {
        "traceSha256": "a" * 64, "checkpointSha256": "b" * 64,
        "modelCalls": [{"seq": 3}, {"seq": 4}, {"seq": 5}],
        "phases": [
            {"traceId": "private ID A", "phase": "prepare", "receiptSeqs": [3], "status": "absent", "slices": []},
            {"traceId": "private ID A", "phase": "prefill", "receiptSeqs": [3], "status": "unfinished",
             "slices": [{"durationNs": None, "startNs": 15, "sliceId": 0}]},
            {"traceId": "private ID A", "phase": "decode", "receiptSeqs": [3], "status": "matched",
             "slices": [{"durationNs": 60, "startNs": 10, "sliceId": 1}],
             "cpuScheduling": {"markerThread": perfetto.scheduling_measurement("observed", 34, 2),
                               "knownProcessThreads": perfetto.scheduling_measurement("observed", 80, 3)},
             "railEnergy": {"status": "observed", "rails": [
                 perfetto.rail_measurement(1234, [(12, 7), (62, 7)], False, False),
                 perfetto.rail_measurement(32, [(15, 10)], False, False),
             ]}},
            {"traceId": "private ID B", "phase": "call", "receiptSeqs": [3, 4], "status": "ambiguous",
             "slices": [{"durationNs": 3, "startNs": 10, "sliceId": 2}]},
            {"traceId": "private ID C", "phase": "load", "receiptSeqs": [], "status": "unmatched",
             "slices": [{"durationNs": 9, "startNs": 20, "sliceId": 3}]},
        ],
    }


class PhaseMetricsTests(unittest.TestCase):
    def test_projection_keeps_separate_scopes_and_trace_local_rails(self):
        source = analysis()
        archive = build(source)
        self.assertEqual(archive["coverage"], dict(matched=1, absent=1, ambiguous=1, unfinished=1))
        self.assertEqual(archive["analysisSha256"], hashlib.sha256(protocol.canonical(source)).hexdigest())
        for private in (b"private", b"startNs", b"sliceId", b"firstSampleNs", b"lastSampleNs", b"traceId"):
            self.assertNotIn(private, protocol.canonical(archive))
        tags, metrics = phase.metrics_and_pins(archive)
        self.assertEqual(tags, {"trollm.measurement_source": "operator-supplied-host-perfetto",
                                "trollm.trace_sha256": "a" * 64, "trollm.checkpoint_sha256": "b" * 64,
                                "trollm.analysis_sha256": archive["analysisSha256"],
                                "trollm.phase_receipt_seq": "all", "trollm.phase_kind": "all",
                                "trollm.phase_cpu_scheduling": "true", "trollm.phase_rail_energy": "true"})
        self.assertEqual(metrics["phase_3_decode_duration_ns"], 60)
        self.assertEqual(metrics["phase_3_decode_cpu_marker_thread_observed_running_ns"], 34)
        self.assertEqual(metrics["phase_3_decode_cpu_known_process_threads_observed_running_ns"], 80)
        rail = "phase_3_decode_rail_" + "a" * 64 + "_"
        self.assertEqual(metrics[rail + "1234_energy_delta_uj"], 0)
        self.assertEqual(metrics[rail + "1234_covered_ns"], 50)
        self.assertEqual(metrics[rail + "32_sample_count"], 1)
        self.assertEqual(metrics[rail + "32_status_single_sample_time"], 1)
        self.assertNotIn(rail + "32_energy_delta_uj", metrics)
        self.assertNotIn(rail + "32_covered_ns", metrics)

    def test_loss_and_epoch_gap_preserve_different_known_coverage(self):
        for loss, outside, expected, covered in (
            (True, False, "trace_loss_reported", 10),
            (False, True, "outside_rail_epoch", None),
        ):
            with self.subTest(status=expected):
                source = analysis()
                row = source["phases"][2]
                cpu_status = "trace_loss_reported" if loss else "no_closed_overlap"
                row["cpuScheduling"] = dict.fromkeys(phase.CPU_SCOPES, perfetto.scheduling_measurement(cpu_status))
                row["railEnergy"] = {"status": expected, "rails": [
                    perfetto.rail_measurement(0, [(21, 10), (31, 20)], loss, outside)
                ]}
                archive = build(source)
                _, metrics = phase.metrics_and_pins(archive)
                rail = f"phase_3_decode_rail_{'a' * 64}_0"
                self.assertEqual(metrics["phase_3_decode_rail_status_" + expected], 1)
                self.assertEqual(metrics.get(rail + "_covered_ns"), covered)
                self.assertNotIn(rail + "_energy_delta_uj", metrics)
                self.assertNotIn("phase_3_decode_cpu_marker_thread_observed_running_ns", metrics)

    def test_selectors_count_each_attributable_match_entry_once(self):
        source = analysis()
        selection = build(source, receipt_seq=4, name="call")
        self.assertEqual(selection["coverage"], dict(matched=0, absent=0, ambiguous=1, unfinished=0))
        self.assertEqual(selection["phases"], [])
        tags, metrics = phase.metrics_and_pins(selection)
        self.assertEqual(len(metrics), 4)
        self.assertEqual(tags["trollm.phase_receipt_seq"], "4")
        self.assertEqual(tags["trollm.phase_kind"], "call")
        self.assertEqual(build(source, receipt_seq=5)["coverage"], dict.fromkeys(phase.COVERAGE, 0))
        self.assertIsNone(build(source, receipt_seq=3, rail=False)["phases"][0]["railEnergy"])
        self.assertIsNone(build(source, name="decode", cpu=False)["phases"][0]["cpuScheduling"])
        for kwargs in ({"receipt_seq": 1}, {"receipt_seq": 0}, {"receipt_seq": True}, {"receipt_seq": 1 << 64},
                       {"name": "private phase"}, {"cpu": False, "rail": False}):
            with self.subTest(selection=kwargs), self.assertRaises(protocol.EvidenceError):
                build(source, **kwargs)

    def test_strict_shape_statuses_and_exact_integers(self):
        archive = build(analysis())
        row = archive["phases"][0]
        rails = row["railEnergy"]
        rail = rails["rails"][0]
        marker = row["cpuScheduling"]["markerThread"]
        process = row["cpuScheduling"]["knownProcessThreads"]
        for target, name, value in (
            (archive, "extra", "string"),
            (archive, "traceSha256", "F" * 64),
            (archive["selection"], "railEnergy", 1),
            (archive["selection"], "receiptSeq", 4),
            (archive["coverage"], "ambiguous", True),
            (archive["coverage"], "absent", 1 << 53),
            (archive["coverage"], "matched", 0),
            (row, "phase", "private phase"),
            (row, "seq", 1 << 64),
            (row, "durationNs", MAX_EXACT + 1),
            (row, "durationNs", 60.0),
            (row, "durationNs", 33),
            (rails, "status", "no_usable_delta"),
            (rails, "status", []),
            (rail, "trackId", 1 << 32),
            (rail, "status", "no_rail_samples"),
            (rail, "status", {}),
            (rail, "sampleCount", 1),
            (rail, "coveredNs", 0),
            (rail, "coveredNs", 61),
            (rail, "energyDeltaUj", MAX_EXACT + 1),
            (rails["rails"][1], "energyDeltaUj", 0),
            (rails["rails"][1], "coveredNs", 5),
            (marker, "observedRunningNs", 81),
            (marker, "observedRunningNs", 0),
            (marker, "overlapSliceCount", False),
            (marker, "overlapSliceCount", 35),
            (process, "observedRunningNs", 33),
            (process, "overlapSliceCount", 1),
            (marker, "status", "trace_loss_reported"),
            (marker, "status", "process_unavailable"),
        ):
            with self.subTest(field=name, value=value), self.assertRaises(protocol.EvidenceError):
                with patch.dict(target, {name: value}):
                    phase.metrics_and_pins(archive)
        for marker_status, process_status in (
            ("observed", "no_closed_overlap"), ("trace_loss_reported", "no_closed_overlap"),
            ("inconsistent_intervals", "no_closed_overlap"), ("no_closed_overlap", "unsupported_trace_format"),
            ("empty_window", "empty_window"),
        ):
            cpu = {scope: (perfetto.scheduling_measurement(status, 10, 1) if status == "observed"
                           else perfetto.scheduling_measurement(status))
                   for scope, status in zip(phase.CPU_SCOPES, (marker_status, process_status))}
            with self.subTest(statuses=(marker_status, process_status)), self.assertRaises(protocol.EvidenceError):
                with patch.dict(row, {"cpuScheduling": cpu}):
                    phase.metrics_and_pins(archive)
        rail["energyDeltaUj"] = MAX_EXACT
        self.assertEqual(max(phase.metrics_and_pins(archive)[1].values()), MAX_EXACT)
        rails["rails"].append(rail.copy())
        with self.assertRaisesRegex(protocol.EvidenceError, "duplicate"):
            phase.metrics_and_pins(archive)

    def test_export_rail_limit_can_be_split_without_dropping_rows(self):
        source = analysis()
        source["phases"] = []
        for name in phase.PHASES[:4]:
            source["phases"].append({
                "phase": name, "status": "matched", "receiptSeqs": [3], "slices": [{"durationNs": 10}],
                "railEnergy": {"status": "observed", "rails": [
                    perfetto.rail_measurement(track, [(0, 3), (10, 5)], False, False)
                    for track in range(phase.MAX_RAIL_TRACKS)
                ]},
            })
        with self.assertRaisesRegex(protocol.EvidenceError, "--receipt-seq and --phase"):
            build(source, cpu=False)
        archive = build(source, receipt_seq=3, name="verify", cpu=False)
        self.assertEqual(len(archive["phases"][0]["railEnergy"]["rails"]), phase.MAX_RAIL_TRACKS)
        archive["phases"].append(copy.deepcopy(archive["phases"][0]))
        archive["selection"]["phase"] = None
        archive["coverage"]["matched"] = 2
        with self.assertRaisesRegex(protocol.EvidenceError, "duplicate"):
            phase.metrics_and_pins(archive)

    def test_shared_fixture_projects_qualified_measurements(self):
        archive = protocol.document(FIXTURE.read_bytes())
        _, metrics = phase.metrics_and_pins(archive)
        self.assertEqual(metrics["phase_4_decode_duration_ns"], 60_000_000)
        self.assertEqual(metrics["phase_4_decode_cpu_marker_thread_observed_running_ns"], 34_000_000)
        self.assertEqual(metrics["phase_4_decode_cpu_known_process_threads_observed_running_ns"], 80_000_000)
        rail = f"phase_4_decode_rail_{archive['traceSha256']}_"
        self.assertEqual(metrics[rail + "0_covered_ns"], 50_000_000)
        self.assertEqual(metrics[rail + "0_energy_delta_uj"], 28)
        self.assertEqual(metrics[rail + "1_energy_delta_uj"], 56)
        self.assertEqual(metrics[rail + "2_status_single_sample_time"], 1)
        self.assertNotIn(rail + "2_energy_delta_uj", metrics)

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_cli_export_analyzes_original_pair_and_publishes_exclusively(self):
        def run(*extra):
            return subprocess.run([sys.executable, perfetto.__file__, "analyze",
                                   "--trace", trace, "--checkpoint", diagnostic,
                                   "--trace-processor", os.environ["TROLLM_TRACE_PROCESSOR"],
                                   *extra], capture_output=True, timeout=65)

        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            trace, diagnostic, output = (root / name for name in ("trace.pftrace", "checkpoint.json", "metrics.json"))
            trace_id = "a" * 32
            tid = 23
            trace_bytes = (
                process_threads((tid, tid))
                + event_bundle([switch(2_000_000, 0, tid), marker(10_000_000, f"B|{tid}|trollm/{trace_id}/decode", tid),
                                marker(70_000_000, f"E|{tid}", tid), switch(80_000_000, tid, 0)])
                + rail_packet(5, descriptors=((7, b"private rail label"),))
                + rail_packet(90, readings=((7, 15, 20), (7, 65, 20)))
            )
            checkpoint_bytes = checkpoint([{"seq": 4, "diagnostics": {"traceCallId": trace_id}}])
            trace.write_bytes(trace_bytes)
            diagnostic.write_bytes(checkpoint_bytes)
            normal = run("--cpu-scheduling", "--rail-energy")
            self.assertEqual(normal.returncode, 0, normal.stderr)
            selected = ("--cpu-scheduling", "--rail-energy", "--metrics-output", output,
                        "--receipt-seq", "4", "--phase", "decode")
            exported = run(*selected)
            self.assertEqual(exported.returncode, 0, exported.stderr)
            self.assertEqual(normal.stdout, exported.stdout)
            raw = output.read_bytes()
            envelope = protocol.document(raw)
            self.assertEqual(envelope["traceSha256"], hashlib.sha256(trace_bytes).hexdigest())
            self.assertEqual(envelope["checkpointSha256"], hashlib.sha256(checkpoint_bytes).hexdigest())
            self.assertEqual(envelope["analysisSha256"], hashlib.sha256(
                protocol.canonical(protocol.document(normal.stdout))
            ).hexdigest())
            self.assertEqual(raw, protocol.canonical(envelope) + b"\n")
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            self.assertEqual(envelope["coverage"], dict(matched=1, absent=0, ambiguous=0, unfinished=0))
            measured = envelope["phases"][0]
            self.assertEqual(measured["durationNs"], 60_000_000)
            self.assertEqual(measured["cpuScheduling"]["markerThread"]["observedRunningNs"], 60_000_000)
            rail, = measured["railEnergy"]["rails"]
            self.assertNotEqual(rail["trackId"], 7)
            self.assertEqual(rail["coveredNs"], 50_000_000)
            self.assertEqual(rail["energyDeltaUj"], 0)
            self.assertNotIn(trace_id.encode(), raw)
            self.assertEqual(run(*selected).returncode, 1)
            self.assertEqual(output.read_bytes(), raw)
            for invalid in (("--receipt-seq", "4"), ("--phase", "decode"), ("--metrics-output", output)):
                self.assertEqual(run(*invalid).returncode, 2)
            other = root / "missing-receipt.json"
            rejected = run("--rail-energy", "--metrics-output", other, "--receipt-seq", "8")
            self.assertEqual(rejected.returncode, 1)
            self.assertIn(b"absent from the checkpoint", rejected.stderr)
            self.assertFalse(other.exists())
            self.assertEqual(trace.read_bytes(), trace_bytes)
            self.assertEqual(diagnostic.read_bytes(), checkpoint_bytes)


if __name__ == "__main__":
    unittest.main()
