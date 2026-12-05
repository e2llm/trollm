from argparse import Namespace
import hashlib
import json
import os
import sqlite3
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zlib

import android_perfetto as perfetto


def varint(number):
    encoded = bytearray()
    while number > 127:
        encoded.append((number & 127) | 128)
        number >>= 7
    return bytes(encoded) + bytes([number])


def scalar(field, value):
    return varint(field << 3) + varint(value)


def msg(field, data):
    return varint((field << 3) | 2) + varint(len(data)) + data


def source(name):
    return msg(2, msg(1, msg(1, name)))


def sched_trace():
    switch = msg(2, scalar(1, 1234) + msg(4, scalar(2, 5678) + scalar(6, 0)))
    return msg(1, msg(1, switch + scalar(3, 1)))


def ftrace_event(timestamp, kind, payload, tid=123):
    return msg(2, scalar(1, timestamp) + scalar(2, tid) + msg(kind, payload))


def marker(timestamp, name, tid=123):
    return ftrace_event(timestamp, 3, msg(2, name.encode()), tid)


def event_bundle(events, cpu=0):
    return msg(1, msg(1, scalar(1, cpu) + b"".join(events)))


def ftrace_stats(phase, cpu=0, *, counters=(), sequence=1, machine=None):
    stats = scalar(1, phase)
    if cpu is not None:
        stats += msg(2, scalar(1, cpu) + b"".join(scalar(field, value) for field, value in counters))
    metadata = b"" if sequence is None else scalar(10, sequence)
    if machine is not None:
        metadata += scalar(98, machine)
    return msg(1, msg(34, stats) + metadata)


def switch(timestamp, prev_tid, next_tid):
    return ftrace_event(timestamp, 4,
                        msg(1, b"previous thread") + scalar(2, prev_tid) + scalar(3, 120)
                        + scalar(4, 1) + msg(5, b"next thread") + scalar(6, next_tid)
                        + scalar(7, 120), tid=prev_tid)


def process_threads(*pairs):
    return msg(1, msg(2, b"".join(
        msg(2, scalar(1, tid) + msg(2, b"private thread name") + scalar(3, pid))
        for tid, pid in pairs
    )))


def rail_packet(timestamp, *, descriptors=(), readings=(), sequence=1, session=90, extra=b""):
    packet = b"" if session is None else scalar(3, session)
    for index, name in descriptors:
        packet += msg(1, scalar(1, index) + msg(2, name) + msg(3, b"private subsystem"))
    for index, measured, energy in readings:
        reading = b""
        for field, value in enumerate((index, measured, energy), 1):
            if value is not None:
                reading += scalar(field, value)
        packet += msg(2, reading)
    return msg(1, scalar(8, timestamp * 1000000) + scalar(10, sequence) + extra + msg(40, packet))


def legacy_rail_header(*, config_uuid=(100, 200), trace_uuid=(100, 200), collect_rails=1):
    power = msg(1, perfetto.POWER) + msg(106, scalar(3, collect_rails))
    config = msg(2, msg(1, power))
    if config_uuid is not None:
        config += scalar(27, config_uuid[0]) + scalar(28, config_uuid[1])
    header = msg(1, msg(33, config))
    if trace_uuid is not None:
        header += msg(1, msg(89, scalar(1, trace_uuid[0]) + scalar(2, trace_uuid[1])))
    return header


def trace_clock(clock_id):
    clocks = b"".join(msg(1, scalar(1, ident) + scalar(2, 1000000))
                      for ident in sorted({clock_id, perfetto.BOOTTIME_CLOCK_ID}))
    return msg(1, msg(6, clocks + scalar(2, clock_id)))


ALPHA_APP = "com.trollm.app.diagnostic"
TRIAL_APP = "com.trollm.app.diagnostic.trial"
RC_APP = "com.trollm.app.diagnostic.rc"


def checkpoint(calls, application_id=ALPHA_APP):
    return json.dumps({"format": perfetto.CHECKPOINT, "modelCalls": calls,
                       "device": {"applicationId": application_id}}).encode()


def frozen_case(case_id, trace_id, model_state="fresh-model"):
    unsupported = model_state is None
    return {
        "id": case_id, "sourceEventSeq": 17, "sourceLinkSha256": hashlib.sha256(case_id.encode()).hexdigest(),
        "requestSha256": "b" * 64, "grammarSha256": "c" * 64 if unsupported else None,
        "modelState": model_state, "finish": "unsupported-bitnet-grammar" if unsupported else "stop",
        "rawReplySha256": None if unsupported else "d" * 64, "replyBytes": None if unsupported else 16,
        "contentOmitted": False,
        "metrics": {} if unsupported else {
            "traceCallId": trace_id, "executorCallMs": 10, "inputTokens": 7, "outputTokens": 1,
            "firstSampledTokenMs": 7, "prepareMs": 2, "prefillMs": 5, "generationMs": 3,
            "nativeSettings": None, "capacity": None,
        },
    }


def frozen_results(cases, preparation_id, **overrides):
    return {
        "format": perfetto.FROZEN_RESULTS, "runId": "8044639b-0ce2-4ecc-8ebd-f7a972f1e402",
        "executionPlatform": "android", "engine": "bitnet", "runtime": "bitnet-i2s", "modelBytes": 1187801280,
        "packSha256": "1" * 64, "casePackSha256": "2" * 64, "sourceSha256": "3" * 64,
        "modelSha256": "4221b252fdd5fd25e15847adfeb5ee88886506ba50b8a34548374492884c2162",
        "state": "succeeded", "planned": len(cases), "completed": len(cases), "pendingCase": None,
        "failure": None, "cancelRequested": False, "elapsedMs": 200, "deviceSamples": [],
        "toolDispatches": 0, "hardwareProfile": None, "omittedDeviceSamples": 0,
        "settings": {"contextTokens": 128, "seed": 0, "temperature": 0, "topP": 1},
        "contentCaptured": False, "includeContent": False, "contentOmissions": 0,
        "preparation": {"tracePreparationId": preparation_id, "weightVerifyMs": 11, "loadMs": 22},
        "device": {"applicationId": ALPHA_APP, "androidSdk": 35, "apkSha256": "5" * 64,
                   "revision": "6" * 40, "model": "synthetic private device model", "manufacturer": "",
                   "abi": "arm64-v8a", "socModel": "", "socManufacturer": "", "firmwareBuild": ""},
        "cases": cases, **overrides,
    }


class AndroidPerfettoTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "private 'trace ; $(false).pftrace"
        self.args = Namespace(output=self.output, adb="adb path", serial="emulator-0123",
                              power=False, model_phases=False, application_id=None, duration=5, max_mib=2)

    def test_new_private_trace_and_source_scope(self):
        rss = msg(1, msg(1, msg(2, scalar(1, 1235) + msg(359, scalar(2, 0) + scalar(4, 4096)))))
        captured = sched_trace() + rss
        with patch.object(perfetto, "adb_bytes", side_effect=[source(perfetto.FTRACE), captured]) as adb:
            report = perfetto.capture(self.args)

        self.assertEqual(adb.call_args_list[0].args,
                         (["adb path", "-s", "emulator-0123"], "source query", ["--query-raw"]))
        command = adb.call_args_list[1]
        self.assertEqual(command.args,
                         (["adb path", "-s", "emulator-0123"], "capture", ["--txt", "-c", "-", "-o", "-"]))
        self.assertEqual(command.kwargs["limit"], 2 * perfetto.MIB)
        self.assertEqual(command.kwargs["timeout"], 20)
        config = command.kwargs["config"]
        self.assertIn(b"duration_ms: 5000", config)
        self.assertIn(b"size_kb: 1984", config)
        self.assertIn(b'"kmem/rss_stat"', config)
        for omitted in (b"android.power", b"linux.process_stats", b"atrace_", b"track_event", b"write_into_file"):
            self.assertNotIn(omitted, config)

        self.assertEqual(report["scope"], "whole_device")
        self.assertLessEqual(report["hostCaptureStartedUtc"], report["hostCaptureEndedUtc"])
        self.assertEqual(report["traceSha256"], hashlib.sha256(captured).hexdigest())
        self.assertEqual(report["traceBytes"], len(captured))
        self.assertEqual(report["schedSwitch"], {"status": "observed", "samples": 1})
        self.assertEqual(report["rssStat"], {"status": "observed", "samples": 1})
        self.assertEqual(report["battery"], {"status": "not_requested", "samples": 0})
        self.assertEqual(report["powerRails"], {"status": "not_requested", "samples": 0})
        self.assertEqual(report["hardwarePerformanceCounters"], {"status": "unknown"})
        self.assertEqual(report["ftraceBundlesReportingLoss"], 1)
        self.assertNotIn("atraceApp", report)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o600)
        self.assertEqual(self.output.read_bytes(), captured)
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_opt_in_profile_requests_only_selected_instrumentation_and_reports_observed_sources(self):
        self.args.model_phases = True
        events = event_bundle([
            marker(2000, f"B|42|trollm/{'a' * 32}/decode"),
            marker(2001, "E|42"),
            marker(2002, f"B|42|trollm/{'A' * 32}/decode"),
            marker(2003, f"B|42|trollm/{'a' * 32}/decodeSuffix"),
            ftrace_event(2004, 11, scalar(1, 2_000_000) + scalar(2, 0)),
            ftrace_event(2005, 341, scalar(1, 0)),  # incomplete event, no temperature value
        ])
        stats = msg(1, msg(34, msg(5, b"ATrace diagnostic") + msg(6, b"thermal/thermal_temperature")))
        stats += msg(1, msg(35, msg(1, scalar(18, 3)) + msg(1, scalar(18, 2))))
        stats += msg(1, msg(35, msg(1, scalar(18, 3)) + msg(1, scalar(18, 3))))
        meminfo = msg(1, msg(7, msg(1, scalar(1, 3) + scalar(2, 4096))))
        advertised = source(perfetto.FTRACE) + source(perfetto.SYS_STATS)
        with patch.object(perfetto, "adb_bytes", side_effect=[advertised, sched_trace() + events + stats + meminfo]) as adb:
            report = perfetto.capture(self.args)
        config = adb.call_args.kwargs["config"]
        self.assertIn(b'atrace_apps: "com.trollm.app.diagnostic.rc"', config)
        self.assertEqual(report["atraceApp"], RC_APP)
        self.assertEqual(config.count(b"atrace_apps:"), 1)
        for name in (b"ftrace/print", b"power/cpu_frequency", b"thermal/thermal_temperature",
                     b"linux.sys_stats", b"MEMINFO_MEM_AVAILABLE"):
            self.assertIn(name, config)
        for name in (b"linux.process_stats", b"android.power", b"atrace_categories", b"android.log"):
            self.assertNotIn(name, config)
        self.assertEqual(report["modelPhaseBegins"], {"status": "observed", "samples": 1})
        self.assertTrue(report["atraceWarningsPresent"])
        self.assertEqual(report["cpuFrequencyChanges"], {"status": "observed", "samples": 1})
        self.assertEqual(report["thermalTemperature"], {"status": "unavailable", "samples": 0})
        self.assertEqual(report["availableMemory"], {"status": "observed", "samples": 1})
        self.assertEqual(report["bufferChunksDiscarded"], 6)

    def test_capture_selects_only_the_requested_diagnostic_package(self):
        self.args.model_phases = True
        for application_id in (ALPHA_APP, TRIAL_APP, RC_APP):
            with self.subTest(application_id=application_id), patch.object(
                perfetto, "adb_bytes", side_effect=[source(perfetto.FTRACE), sched_trace()]
            ) as adb:
                self.args.application_id = application_id
                report = perfetto.capture(self.args)
                config = adb.call_args.kwargs["config"]
                self.assertEqual(report["atraceApp"], application_id)
                self.assertEqual(config.count(b"atrace_apps:"), 1)
                self.assertIn(f'atrace_apps: "{application_id}"'.encode(), config)
                self.output.unlink()
        self.args.application_id = RC_APP + ".other"
        with patch.object(perfetto, "adb_bytes") as adb, self.assertRaisesRegex(perfetto.TraceError, "known diagnostic"):
            perfetto.capture(self.args)
        adb.assert_not_called()

    def test_opt_in_profile_without_sys_stats_source_or_app_markers(self):
        self.args.model_phases = True
        with patch.object(perfetto, "adb_bytes", side_effect=[source(perfetto.FTRACE), sched_trace()]) as adb:
            report = perfetto.capture(self.args)
        self.assertNotIn(b"linux.sys_stats", adb.call_args.kwargs["config"])
        self.assertEqual(report["availableMemory"], {"status": "not_advertised", "samples": 0})
        self.assertEqual(report["modelPhaseBegins"], {"status": "no_samples", "samples": 0})
        self.assertFalse(report["atraceWarningsPresent"])
        self.assertIsNone(report["bufferChunksDiscarded"])

    def test_atrace_warning_is_distinct_from_unavailable_print_event(self):
        self.args.model_phases = True
        warning_text = "Unrelated ATrace category is unavailable"
        warning = msg(5, warning_text.encode())
        missing_print = msg(6, b"ftrace/print")
        for stats, expected in ((warning, "no_samples"), (warning + missing_print, "unavailable")):
            trace = sched_trace() + msg(1, msg(34, stats))
            with self.subTest(expected=expected), patch.object(perfetto, "adb_bytes",
                                                               side_effect=[source(perfetto.FTRACE), trace]):
                report = perfetto.capture(self.args)
            self.assertEqual(report["modelPhaseBegins"], {"status": expected, "samples": 0})
            self.assertTrue(report["atraceWarningsPresent"])
            self.assertNotIn(warning_text, json.dumps(report))
            self.output.unlink()

    def test_discard_total_requires_an_explicit_counter_for_every_buffer(self):
        def stats(*buffers):
            return msg(1, msg(35, b"".join(msg(1, buffer) for buffer in buffers)))

        missing = scalar(2, 10)  # chunks_written, with no chunks_discarded field
        zero = scalar(18, 0)
        positive = scalar(18, 4)
        for trace, expected, loss in ((stats(), None, 0), (stats(missing), None, 0), (stats(zero), 0, 0),
                                      (stats(positive, missing), None, 1), (stats(positive, zero), 4, 1),
                                      (stats(positive) + stats(missing), None, 1),
                                      (stats(positive) + stats(zero), 0, 1),
                                      (stats(scalar(13, 20)) + stats(zero), 0, 1)):
            with self.subTest(trace=trace, expected=expected):
                counts = perfetto.trace_counts(trace, model_phases=True)
                self.assertEqual(counts.get("bufferChunksDiscarded"), expected)
                self.assertEqual(counts["traceBufferLossObserved"], loss)

    def test_sample_requires_timestamp_and_decoded_measurement_fields(self):
        def ftrace_event(raw):
            return msg(1, msg(1, msg(2, raw)))

        switch = scalar(2, 13) + scalar(6, 0)
        for raw in (msg(4, switch), scalar(1, 2) + msg(4, scalar(2, 13)),
                    scalar(1, 2) + msg(313, scalar(1, 0)), scalar(1, 2) + msg(359, scalar(1, 4096))):
            self.assertFalse(perfetto.trace_counts(ftrace_event(raw)))
        with self.assertRaises(perfetto.TraceError):
            perfetto.trace_counts(ftrace_event(scalar(1, 2) + msg(4, switch + b"\xff")))
        self.assertEqual(perfetto.trace_counts(ftrace_event(scalar(1, 2) + msg(313, scalar(1, 0) + scalar(2, 0))))["rssStat"], 1)
        self.assertFalse(perfetto.trace_counts(msg(1, msg(40, msg(2, scalar(3, 100))))))

    def test_ftrace_stats_loss_requires_matched_cpu_writer_machine_and_counter(self):
        for field in (3, 4, 8):
            with self.subTest(field=field):
                begin = ftrace_stats(1, counters=((field, 10),))
                end = ftrace_stats(2, counters=((field, 11),))
                self.assertTrue(perfetto.ftrace_stats_loss(begin + end))
                self.assertTrue(perfetto.ftrace_stats_loss(begin + end + ftrace_stats(2)))
                self.assertTrue(perfetto.ftrace_stats_loss(begin + end + begin + ftrace_stats(2, counters=((field, 9),))))
                for trace in (
                    begin,
                    end,
                    ftrace_stats(1) + end,
                    begin + ftrace_stats(2, counters=((field, 10),)),
                    begin + ftrace_stats(2, cpu=1, counters=((field, 11),)),
                    begin + ftrace_stats(2, sequence=2, counters=((field, 11),)),
                    begin + ftrace_stats(2, sequence=None, counters=((field, 11),)),
                    begin + ftrace_stats(2, machine=1, counters=((field, 11),)),
                ):
                    self.assertFalse(perfetto.ftrace_stats_loss(trace))

    def test_ftrace_stats_loss_limits_retained_cpu_baselines(self):
        trace = ftrace_stats(1, cpu=0, sequence=1) + ftrace_stats(1, cpu=1, sequence=2)
        with patch.object(perfetto, "MAX_FTRACE_CPU_BASELINES", 1):
            with self.assertRaisesRegex(perfetto.TraceError, "Too many ftrace CPU stats baselines"):
                perfetto.ftrace_stats_loss(trace)

    def test_cpu_scheduling_rejects_both_compressed_packet_types(self):
        for field in (50, 133):
            with self.subTest(field=field):
                counts = perfetto.trace_counts(msg(1, msg(field, b"compressed")), model_phases=True)
                phases = [{"status": "matched", "slices": [{"durationNs": 1}]}]
                with patch.object(perfetto, "scheduling_rows") as query:
                    perfetto.phase_scheduling(None, None, phases, counts)
                query.assert_not_called()
                self.assertEqual(phases[0]["cpuScheduling"], {
                    "markerThread": self.scheduling_measurement("unsupported_trace_format"),
                    "knownProcessThreads": self.scheduling_measurement("unsupported_trace_format"),
                })

    def test_power_requested_without_advertised_source(self):
        self.args.power = True
        with patch.object(perfetto, "adb_bytes",
                          side_effect=[source(perfetto.FTRACE), sched_trace()]) as adb:
            report = perfetto.capture(self.args)
        self.assertNotIn(b"android.power", adb.call_args.kwargs["config"])
        self.assertEqual(report["rssStat"], {"status": "no_samples", "samples": 0})
        self.assertEqual(report["battery"]["status"], "not_advertised")
        self.assertEqual(report["powerRails"]["status"], "not_advertised")

    def test_power_observed_requires_numeric_fields(self):
        self.args.power = True
        sources = source(perfetto.FTRACE) + source(perfetto.POWER)
        battery = msg(1, msg(38, scalar(3, 0)))
        rails = msg(1, msg(40, msg(1, scalar(1, 1))))
        with patch.object(perfetto, "adb_bytes", side_effect=[sources, sched_trace() + battery + rails]) as adb:
            report = perfetto.capture(self.args)
        self.assertIn(b"collect_power_rails: true", adb.call_args.kwargs["config"])
        self.assertEqual(report["battery"], {"status": "observed", "samples": 1})
        self.assertEqual(report["powerRails"], {"status": "no_samples", "samples": 0})
        rail_sample = msg(1, msg(40, msg(2, scalar(1, 1) + scalar(2, 50) + scalar(3, 100))))
        self.assertEqual(perfetto.trace_counts(rail_sample)["powerRails"], 1)

    def test_unavailable_rss_event_is_distinct_from_no_samples(self):
        stats = msg(1, msg(34, msg(6, b"kmem/rss_stat")))
        with patch.object(perfetto, "adb_bytes",
                          side_effect=[source(perfetto.FTRACE), sched_trace() + stats]):
            report = perfetto.capture(self.args)
        self.assertEqual(report["rssStat"], {"status": "unavailable", "samples": 0})

    def test_capture_requires_scheduler_source_and_samples(self):
        for advertised, captured, error in [
            (source(perfetto.POWER), b"", "did not advertise"),
            (source(perfetto.FTRACE), b"", "no sched_switch"),
            (source(perfetto.FTRACE), msg(1, msg(33, b"config only")), "no sched_switch"),
            (source(perfetto.FTRACE), sched_trace()[:-1], "Truncated Perfetto"),
        ]:
            with self.subTest(error=error), patch.object(perfetto, "adb_bytes",
                                                       side_effect=[advertised, captured]):
                with self.assertRaisesRegex(perfetto.TraceError, error):
                    perfetto.capture(self.args)
                self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_existing_output_symlink_and_publish_race(self):
        target = self.output.parent / "missing"
        self.output.symlink_to(target)
        with patch.object(perfetto, "adb_bytes") as adb:
            with self.assertRaisesRegex(perfetto.TraceError, "already exists"):
                perfetto.capture(self.args)
            adb.assert_not_called()
        self.assertTrue(self.output.is_symlink())
        with self.assertRaises(FileExistsError):
            perfetto.publish_trace(self.output, sched_trace())
        self.assertTrue(self.output.is_symlink())
        self.assertFalse(target.exists())
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_host_transport_binary_status_timeout_and_cap(self):
        for code, match in [
            ("raise SystemExit(42)", "ADB exit 42"),
            ("import time; time.sleep(10)", "timed out"),
            ("import os; os.write(1, bytes(9000))", "exceeded the byte limit"),
        ]:
            with self.subTest(match=match), self.assertRaisesRegex(perfetto.TraceError, match):
                perfetto.adb_bytes([sys.executable, "-c", code], "test", [], timeout=0.5, limit=8)
        code = "import os, sys; os.write(1, sys.stdin.buffer.read())"
        binary = b"\x00\x01\x0a\x0d\xff"
        result = perfetto.adb_bytes([sys.executable, "-c", code], "test", [],
                                    timeout=2, limit=len(binary), config=binary)
        self.assertEqual(result, binary)
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_cli_requires_whole_device_acknowledgment(self):
        with patch.object(sys, "argv", ["android_perfetto.py", "--serial", "emulator-0123",
                                       "--duration", "2", "--max-mib", "1",
                                       "--output", os.fspath(self.output)]), \
                patch("sys.stderr"), patch.object(perfetto, "adb_bytes") as adb:
            with self.assertRaises(SystemExit) as ex:
                perfetto.main()
            self.assertEqual(ex.exception.code, 2)
            adb.assert_not_called()

    def test_exact_matching_reports_missing_unfinished_duplicate_and_unmatched_slices(self):
        call_id = "a" * 32
        prep_id = "b" * 32
        other_id = "c" * 32
        calls = [
            {"seq": 1, "diagnostics": {"traceCallId": call_id, "tracePreparationId": prep_id}},
            {"seq": 2, "diagnostics": {"tracePreparationId": prep_id}},
            {"seq": 3, "modelIo": {"prompt": "private prompt contents"}},
        ]
        diagnostic = json.dumps({"format": perfetto.CHECKPOINT, "modelCalls": calls,
                                 "device": {"applicationId": ALPHA_APP},
                                 "runId": "private arbitrary run label",
                                 "workerId": "cfab7bdb-40b2-4f40-b6b0-09c6ec9a3c6d"}).encode()
        csv_output = ("id,ts,dur,name\n"
                      f'1,20,10,"trollm/{call_id}/prefill"\n'
                      f'2,40,-1,"trollm/{call_id}/decode"\n'
                      f'3,10,0,"trollm/{prep_id}/verify"\n'
                      f'4,15,2,"trollm/{other_id}/load"\n'
                      f'5,21,9,"trollm/{call_id}/prefill"\n'
                      f'6,16,4,"trollm/{call_id}/verify"\n'
                      f'7,17,0,"trollm/{call_id}/call"\n').encode()
        source_path = self.output.parent / "diagnostic.json"
        source_path.write_bytes(diagnostic)
        self.output.write_bytes(sched_trace())
        args = Namespace(checkpoint=source_path, trace=self.output, trace_processor=Path("trace_processor_shell"))
        with patch.object(perfetto.subprocess, "run", return_value=Namespace(stdout=csv_output)) as process:
            report = perfetto.analyze(args)
        phases = {(p["traceId"], p["phase"]): p for p in report["phases"]}
        self.assertTrue(all("cpuScheduling" not in p for p in phases.values()))
        for value in ("private prompt contents", "private arbitrary run label", "cfab7bdb-40b2-4f40-b6b0-09c6ec9a3c6d"):
            self.assertNotIn(value, json.dumps(report))
        self.assertEqual(report["modelCalls"][-1], {"seq": 3, "traceCallId": None, "tracePreparationId": None})
        self.assertEqual(report["checkpointSha256"], hashlib.sha256(diagnostic).hexdigest())
        self.assertEqual(report["applicationId"], ALPHA_APP)
        self.assertEqual(report["ftraceBundlesReportingLoss"], 1)
        self.assertEqual(phases[(call_id, "prepare")]["status"], "absent")
        self.assertEqual(phases[(call_id, "decode")]["status"], "unfinished")
        self.assertIsNone(phases[(call_id, "decode")]["slices"][0]["durationNs"])
        self.assertEqual(phases[(call_id, "prefill")]["status"], "ambiguous")
        self.assertEqual(len(phases[(call_id, "prefill")]["slices"]), 2)
        self.assertEqual(phases[(prep_id, "verify")]["status"], "ambiguous")
        self.assertEqual(phases[(prep_id, "verify")]["receiptSeqs"], [1, 2])
        self.assertEqual(len(phases[(prep_id, "verify")]["slices"]), 1)
        self.assertEqual(phases[(other_id, "load")]["status"], "unmatched")
        self.assertEqual(phases[(call_id, "verify")]["status"], "unmatched")
        self.assertEqual(phases[(call_id, "call")]["status"], "matched")
        self.assertEqual(phases[(call_id, "call")]["slices"][0]["durationNs"], 0)
        command = process.call_args.args[0]
        self.assertEqual(command[:2], [args.trace_processor.absolute(), "-Q"])
        self.assertNotIn(call_id, command[2])
        self.assertTrue(process.call_args.kwargs["check"])

    def test_phase_query_excludes_other_named_processes_and_preserves_unidentified_slices(self):
        names = (ALPHA_APP, TRIAL_APP, RC_APP, RC_APP + ".other", RC_APP + ":remote", None, RC_APP[:15])
        call_id = "a" * 32
        local = sqlite3.connect(":memory:")
        self.addCleanup(local.close)
        local.executescript("""
            CREATE TABLE slice(id, ts, dur, name, track_id);
            CREATE TABLE thread_track(id, utid);
            CREATE TABLE thread(utid, upid);
            CREATE TABLE process(upid, name);
        """)
        for i, name in enumerate(names, 1):
            local.execute("INSERT INTO slice VALUES(?, 0, 1, ?, ?)", (i, f"trollm/{call_id}/prefill", i))
            local.execute("INSERT INTO thread_track VALUES(?, ?)", (i, i))
            local.execute("INSERT INTO thread VALUES(?, ?)", (i, i))
            local.execute("INSERT INTO process VALUES(?, ?)", (i, name))

        def run_query(_processor, _trace, query):
            rows = local.execute(query)
            return ("id,ts,dur,name\n" + "".join(
                f'{i},{ts},{duration},"{name}"\n' for i, ts, duration, name in rows
            )).encode()

        self.output.write_bytes(sched_trace())
        source = self.output.parent / "diagnostic.json"
        args = Namespace(checkpoint=source, trace=self.output, trace_processor=Path("trace_processor_shell"))
        with patch.object(perfetto, "run_trace_query", side_effect=run_query):
            for i, application_id in enumerate(names[:3], 1):
                with self.subTest(application_id=application_id):
                    source.write_bytes(checkpoint([{"seq": 1, "diagnostics": {"traceCallId": call_id}}], application_id))
                    report = perfetto.analyze(args)
                    self.assertEqual(report["applicationId"], application_id)
                    prefill = next(row for row in report["phases"] if row["phase"] == "prefill")
                    self.assertEqual([row["sliceId"] for row in prefill["slices"]], [i, 6, 7])
            source.write_bytes(checkpoint([], names[3]))
            with self.assertRaisesRegex(perfetto.TraceError, "known Android diagnostic"):
                perfetto.analyze(args)

    def test_frozen_projection_preserves_all_three_known_applications(self):
        report = frozen_results([frozen_case("one", "a" * 32)], None)
        for application_id in (ALPHA_APP, TRIAL_APP, RC_APP):
            with self.subTest(application_id=application_id):
                report["device"]["applicationId"] = application_id
                self.assertEqual(perfetto.frozen_session(report)[1]["device"]["applicationId"], application_id)
        report["device"]["applicationId"] = RC_APP + ".other"
        with self.assertRaisesRegex(perfetto.TraceError, "Android diagnostic APK"):
            perfetto.frozen_session(report)

    def test_ordinary_unscored_captured_replay_preserves_source_proof(self):
        original_source = {
            "checkpointSha256": "3" * 64, "runSha256": "4" * 64, "eventSha256": "5" * 64,
            "installationSha256": "6" * 64, "slotSha256": "7" * 64, "taskRefSha256": "8" * 64,
            "originalReplyPresent": False,
        }
        case = frozen_case("captured-17", "a" * 32)
        case["sourceLinkSha256"] = hashlib.sha256(perfetto.protocol.canonical(original_source)).hexdigest()
        report = frozen_results([case], None, casePackSha256=None, capturedSource=original_source)
        report["device"]["applicationId"] = "com.trollm.app"
        _, session = perfetto.frozen_session(report)
        self.assertEqual(session["capturedSource"], original_source)
        self.assertIsNone(session["casePackSha256"])
        self.assertEqual(session["device"]["applicationId"], "com.trollm.app")
        original_source["checkpointSha256"] = "9" * 64
        with self.assertRaises(perfetto.TraceError):
            perfetto.frozen_session(report)
        report.pop("capturedSource")
        with self.assertRaises(perfetto.TraceError):
            perfetto.frozen_session(report)

    def test_frozen_projection_requires_android_identity_and_terminal_coverage(self):
        good = frozen_results([frozen_case("one", "a" * 32)], None)
        invalid = (
            {"executionPlatform": "linux"}, {"state": "running"}, {"runId": "not a run ID"},
            {"modelBytes": 1024}, {"modelSha256": "4" * 64},
            {"state": "failed", "failure": "weight_verification_failed"},
            {"device": {**good["device"], "applicationId": "com.trollm.app.lookalike"}},
            {"device": {**good["device"], "apkSha256": "x" * 64}}, {"completed": True}, {"planned": 17},
            {"toolDispatches": 1}, {"preparation": {"tracePreparationId": "A" * 32}},
            {"pendingCase": {"id": "one", "requestSha256": "b" * 64}},
            {"cases": [frozen_case("one", "a" * 32), frozen_case("one", "a" * 32, "reused-model")],
             "planned": 2, "completed": 2},
            {"cases": [frozen_case("one", "A" * 32)]},
            {"cases": [{**frozen_case("one", None, None), "metrics": {"traceCallId": "a" * 32}}]},
        )
        for overrides in invalid:
            with self.subTest(fields=overrides.keys()), self.assertRaises(perfetto.TraceError):
                perfetto.frozen_session({**good, **overrides})

    def test_frozen_analysis_keeps_candidate_slices_when_trace_reports_loss(self):
        call_id = "a" * 32
        self.output.write_bytes(sched_trace())
        source = self.output.parent / "frozen.json"
        source.write_text(json.dumps(frozen_results([frozen_case("one", call_id)], None)), encoding="utf-8")
        args = Namespace(checkpoint=source, trace=self.output, trace_processor=Path("trace_processor_shell"),
                         cpu_scheduling=True, rail_energy=True)
        csv_output = f'id,ts,dur,name\n1,10,15,"trollm/{call_id}/prefill"\n'.encode()
        with patch.object(perfetto.subprocess, "run", return_value=Namespace(stdout=csv_output)) as process:
            result = perfetto.analyze(args)
        process.assert_called_once()
        phase = next(p for p in result["phases"] if p["phase"] == "prefill")
        self.assertEqual(phase["status"], "trace_loss_reported")
        self.assertIsNone(phase["durationNs"])
        self.assertEqual(phase["slices"][0]["durationNs"], 15)
        self.assertNotIn("cpuScheduling", phase)
        self.assertNotIn("railEnergy", phase)

    def test_frozen_phase_ambiguity_is_scoped_by_id_and_phase(self):
        trace_id = "a" * 32
        cases = [frozen_case("one", trace_id), frozen_case("two", trace_id, "reused-model")]
        owners, _ = perfetto.frozen_session(frozen_results(cases, trace_id))
        window = {"sliceId": 1, "startNs": 10, "durationNs": 15}
        phases = perfetto.match_phases(owners, {(trace_id, "verify"): [window],
                                                (trace_id, "prefill"): [window]}, owner_field="owners")
        by_name = {phase["phase"]: phase for phase in phases}
        self.assertEqual(by_name["verify"]["status"], "matched")
        self.assertEqual(by_name["verify"]["owners"], [{"kind": "preparation"}])
        self.assertEqual(by_name["prefill"]["status"], "ambiguous")
        self.assertEqual(by_name["prefill"]["owners"], [{"kind": "case", "id": "one"}, {"kind": "case", "id": "two"}])

    def test_frozen_analysis_rejects_sequence_based_metrics_output(self):
        source = self.output.parent / "frozen.json"
        source.write_text(json.dumps(frozen_results([frozen_case("one", "a" * 32)], None)), encoding="utf-8")
        destination = self.output.parent / "metrics.json"
        result = subprocess.run(
            [sys.executable, perfetto.__file__, "analyze", "--checkpoint", source, "--trace", self.output,
             "--trace-processor", self.output, "--cpu-scheduling", "--metrics-output", destination],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("requires an Android workflow checkpoint with receipt sequences", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse(destination.exists())

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_trace_processor_joins_a_frozen_session_to_its_cases_and_shared_preparation(self):
        prep_id, first_id, second_id, unknown_id = (char * 32 for char in "abcd")
        self.output.write_bytes(process_threads((123, 42), (124, 42)) + event_bundle([
            switch(9900, 0, 124),
            marker(10000, f"B|42|trollm/{prep_id}/verify", tid=124),
            marker(10100, "E|42", tid=124),
            marker(10200, f"B|42|trollm/{prep_id}/load", tid=124),
            marker(10400, "E|42", tid=124),
            switch(10450, 124, 123),
            marker(10500, f"B|42|trollm/{first_id}/prefill"),
            marker(10600, "E|42"),
            switch(10650, 123, 0),
            marker(10700, f"B|42|trollm/{second_id}/prepare"),
            marker(10800, "E|42"),
            marker(10900, f"B|42|trollm/{second_id}/prepare"),
            marker(11000, "E|42"),
            marker(11100, f"B|42|trollm/{unknown_id}/decode"),
            marker(11200, "E|42"),
            marker(11300, f"B|42|trollm/{second_id}/decode"),
        ]))
        cases = [frozen_case("first", first_id), frozen_case("second", second_id, "reused-model"),
                 frozen_case("unsupported", None, None), frozen_case("no-marker", None, "reused-model")]
        cases[0]["responseText"] = "synthetic private reply"
        pending = {"id": "pending", "requestSha256": "7" * 64}
        export = frozen_results(cases, prep_id, state="interrupted", failure="worker_interrupted", elapsedMs=None,
                                planned=6, pendingCase=pending, contentCaptured=True, includeContent=True)
        source = self.output.parent / "frozen.json"
        raw = json.dumps(export)
        source.write_text(raw, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-m", "integrations.evidence.android_perfetto", "analyze", "--checkpoint", source,
             "--trace", self.output, "--trace-processor", os.environ["TROLLM_TRACE_PROCESSOR"],
             "--cpu-scheduling", "--rail-energy"],
            cwd=Path(perfetto.__file__).resolve().parents[2], check=True, capture_output=True, text=True, timeout=65,
        )
        report = json.loads(result.stdout)
        self.assertEqual(report["scope"], perfetto.FROZEN_SCOPE)
        self.assertEqual(report["frozenResultsSha256"], hashlib.sha256(raw.encode()).hexdigest())
        for value in ("private reply", "private device model", "sourceEventSeq", "receiptSeqs", "modelCalls"):
            self.assertNotIn(value, result.stdout)
        session = report["session"]
        self.assertEqual(session["runId"], export["runId"])
        self.assertEqual(session["device"]["apkSha256"], export["device"]["apkSha256"])
        self.assertEqual(session["state"], "interrupted")
        self.assertEqual(session["pendingCase"], pending)
        self.assertEqual((session["planned"], session["completed"], session["unreportedCases"]), (6, 4, 1))
        self.assertEqual(session["preparation"], {"tracePreparationId": prep_id})
        self.assertEqual([row["traceCallId"] for row in session["cases"]], [first_id, second_id, None, None])
        self.assertEqual(session["cases"][2]["finish"], "unsupported-bitnet-grammar")
        phases = {(phase["traceId"], phase["phase"]): phase for phase in report["phases"]}
        load = phases[prep_id, "load"]
        self.assertEqual((load["status"], load["durationNs"], load["owners"]),
                         ("matched", 200, [{"kind": "preparation"}]))
        self.assertEqual(load["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("observed", 200, 1),
            "knownProcessThreads": self.scheduling_measurement("observed", 200, 1),
        })
        self.assertEqual(load["railEnergy"], {"status": "no_rail_samples", "rails": []})
        prefill = phases[first_id, "prefill"]
        self.assertEqual((prefill["status"], prefill["durationNs"], prefill["owners"]),
                         ("matched", 100, [{"kind": "case", "id": "first"}]))
        self.assertEqual(prefill["cpuScheduling"]["markerThread"], self.scheduling_measurement("observed", 100, 1))
        for trace_id, name, status in ((first_id, "prepare", "absent"), (second_id, "prepare", "ambiguous"),
                                       (second_id, "decode", "unfinished"), (unknown_id, "decode", "unmatched")):
            row = phases[trace_id, name]
            self.assertEqual(row["status"], status)
            self.assertIsNone(row["durationNs"])
            self.assertNotIn("cpuScheduling", row)
            self.assertNotIn("railEnergy", row)

    def test_analyzer_uses_the_same_bounded_bytes_after_trace_path_replacement(self):
        original = sched_trace()
        self.output.write_bytes(original)
        source = self.output.parent / "diagnostic.json"
        source.write_bytes(checkpoint([]))
        replacement = self.output.parent / "replacement.pftrace"
        with replacement.open("wb") as stream:
            stream.truncate(16 * perfetto.MIB + 1)
        snapshots = []

        def run_query(command, **_):
            replacement.replace(self.output)
            snapshot = command[-1]
            snapshots.append(snapshot)
            self.assertNotEqual(snapshot, self.output)
            self.assertEqual(stat.S_IMODE(snapshot.stat().st_mode), 0o600)
            self.assertEqual(snapshot.read_bytes(), original)
            return Namespace(stdout=b"id,ts,dur,name\n")

        args = Namespace(checkpoint=source, trace=self.output, trace_processor=Path("trace_processor_shell"))
        with patch.object(perfetto.subprocess, "run", side_effect=run_query) as process:
            report = perfetto.analyze(args)
            self.assertEqual(report["traceSha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual(report["ftraceBundlesReportingLoss"], 1)
            self.assertFalse(snapshots[0].exists())
            with self.assertRaisesRegex(perfetto.TraceError, "exceeded the byte limit"):
                perfetto.analyze(args)
            process.assert_called_once()

    def test_private_snapshot_is_removed_when_query_times_out(self):
        self.output.write_bytes(sched_trace())
        source = self.output.parent / "diagnostic.json"
        source.write_bytes(checkpoint([]))
        args = Namespace(checkpoint=source, trace=self.output, trace_processor=Path("trace_processor_shell"))
        with patch.object(perfetto.subprocess, "run", side_effect=perfetto.subprocess.TimeoutExpired([], 30)) as process:
            with self.assertRaisesRegex(perfetto.TraceError, "query timed out"):
                perfetto.analyze(args)
        self.assertFalse(process.call_args.args[0][-1].exists())

    def test_scheduling_reads_the_same_snapshot_and_caps_rows(self):
        call_id = "a" * 32
        original = event_bundle([switch(10, 0, 123), switch(100, 123, 0)])
        self.output.write_bytes(original)
        source = self.output.parent / "diagnostic.json"
        source.write_bytes(checkpoint([{"seq": 1, "diagnostics": {"traceCallId": call_id}}]))
        snapshots = []

        def run_query(command, **_):
            snapshot = command[-1]
            snapshots.append(snapshot)
            self.output.write_bytes(b"replacement")
            self.assertEqual(snapshot.read_bytes(), original)
            if len(snapshots) == 1:
                return Namespace(stdout=f"id,ts,dur,name\n1,15,30,trollm/{call_id}/prefill\n".encode())
            self.assertNotIn(call_id, command[2])
            self.assertIn("LIMIT 2", command[2])
            return Namespace(stdout=(b"kind,id,utid,upid,start_ns,end_ns\n"
                                     b"0,1,1,2,0,0\n1,0,1,2,10,20\n1,0,1,2,30,40\n"))

        args = Namespace(trace=self.output, checkpoint=source, cpu_scheduling=True,
                         trace_processor=Path("trace_processor_shell"))
        with patch.object(perfetto.subprocess, "run", side_effect=run_query), patch.object(perfetto, "MAX_SCHED_ROWS", 1):
            with self.assertRaisesRegex(perfetto.TraceError, "too many relevant scheduler intervals"):
                perfetto.analyze(args)
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertFalse(snapshots[0].exists())

    def test_local_file_reader_rejects_fifo_without_waiting_for_writer(self):
        os.mkfifo(self.output)
        with self.assertRaisesRegex(perfetto.TraceError, "regular local input file"):
            perfetto.read_local(self.output, 100)

    def test_receipt_projection_rejects_malformed_ids_and_unordered_sequences(self):
        invalid = (
            [{"seq": 1, "diagnostics": {"traceCallId": "A" * 32}}],
            [{"seq": True}],
            [{"seq": 1 << 64}],
            [{"seq": 1}, {"seq": 1}],
            [{"seq": 5}, {"seq": 4}],
        )
        for calls in invalid:
            with self.subTest(calls=calls), self.assertRaises(perfetto.TraceError):
                perfetto.receipt_ids(checkpoint(calls))

    def test_receipt_projection_enforces_checkpoint_v1_receipt_limit(self):
        calls = [{"seq": seq} for seq in range(1, 129)]
        self.assertEqual(len(perfetto.receipt_ids(checkpoint(calls))), 128)
        with self.assertRaisesRegex(perfetto.TraceError, "Invalid Android diagnostic modelCalls"):
            perfetto.receipt_ids(checkpoint([*calls, {"seq": 129}]))

    def test_duplicate_receipt_field_is_rejected_by_script_and_module(self):
        source = self.output.parent / "duplicate.json"
        source.write_text('{"format":"trollm.android-diagnostic.v1","modelCalls":[{"seq":1,"diagnostics":'
                          '{"traceCallId":"private content","traceCallId":null}}]}', encoding="utf-8")
        with self.assertRaisesRegex(perfetto.TraceError, "Duplicate JSON field"):
            perfetto.receipt_ids(source.read_bytes())
        for command in ([perfetto.__file__], ["-m", "integrations.evidence.android_perfetto"]):
            with self.subTest(command=command):
                result = subprocess.run([sys.executable, *command, "analyze", "--checkpoint", source,
                                         "--trace", self.output, "--trace-processor", self.output],
                                        cwd=Path(perfetto.__file__).resolve().parents[2],
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stderr, "error: Duplicate JSON field.\n")
                self.assertEqual(result.stdout, "")

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_trace_processor_reads_synchronous_atrace_markers(self):
        call_id = "a" * 32
        other_id = "b" * 32
        self.output.write_bytes(event_bundle([
            marker(10000, f"B|42|trollm/{call_id}/prefill"),
            marker(10100, "B|42|unrelated annotation"),
            marker(10200, "E|42"),
            marker(10300, "E|42"),
            marker(10400, f"B|42|trollm/{other_id}/load", tid=124),
            marker(10500, "E|42", tid=124),
            marker(10510, f"B|42|trollm/{call_id}/call"),
            marker(10520, "E|42"),
            marker(10530, f"B|42|trollm/{call_id}/call"),
            marker(10540, "E|42"),
            marker(10600, f"B|42|trollm/{call_id}/decode"),
            marker(10700, f"B|42|trollm/{'A' * 32}/verify", tid=124),
            marker(10800, "E|42", tid=124),
        ]))
        diagnostic_path = self.output.parent / "diagnostic.json"
        diagnostic_path.write_bytes(checkpoint([{"seq": 4, "diagnostics": {"traceCallId": call_id}}]))
        args = Namespace(trace=self.output, checkpoint=diagnostic_path,
                         trace_processor=Path(os.environ["TROLLM_TRACE_PROCESSOR"]))
        result = perfetto.analyze(args)
        phases = {(p["traceId"], p["phase"]): p for p in result["phases"]}
        self.assertEqual(len(phases), 5)
        self.assertEqual(phases[(call_id, "prefill")]["status"], "matched")
        self.assertEqual(phases[(call_id, "prefill")]["slices"][0]["durationNs"], 300)
        self.assertEqual(phases[(call_id, "decode")]["status"], "unfinished")
        self.assertEqual(phases[(call_id, "prepare")]["status"], "absent")
        self.assertEqual(phases[(other_id, "load")]["status"], "unmatched")
        self.assertEqual(phases[(call_id, "call")]["status"], "ambiguous")
        self.assertEqual(len(phases[(call_id, "call")]["slices"]), 2)
        args.cpu_scheduling = True
        with patch.dict(os.environ, AI_AGENT="1"):
            result = perfetto.analyze(args)
        measured = [p for p in result["phases"] if "cpuScheduling" in p]
        self.assertEqual([p["phase"] for p in measured], ["prefill"])
        self.assertEqual(measured[0]["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("no_closed_overlap"),
            "knownProcessThreads": self.scheduling_measurement("no_closed_overlap"),
        })
        with patch.object(perfetto, "MAX_ROWS", 2):
            with self.assertRaisesRegex(perfetto.TraceError, "too many model-phase slices"):
                perfetto.analyze(args)

    @staticmethod
    def scheduling_measurement(status, running=None, count=None):
        return {"status": status, "observedRunningNs": running, "overlapSliceCount": count}

    def analyze_sched_fixture(self, trace, call_id, *, flags=("--cpu-scheduling",)):
        self.output.write_bytes(trace)
        diagnostic_path = self.output.parent / "diagnostic.json"
        diagnostic_path.write_bytes(checkpoint([{"seq": 4, "diagnostics": {"traceCallId": call_id}}]))
        result = subprocess.run(
            [sys.executable, perfetto.__file__, "analyze", *flags,
             "--trace", self.output, "--checkpoint", diagnostic_path,
             "--trace-processor", os.environ["TROLLM_TRACE_PROCESSOR"]],
            check=True, capture_output=True, text=True, timeout=65,
        )
        for value in ("private thread name", "previous thread", "next thread", str(self.output)):
            self.assertNotIn(value, result.stdout)
        return {phase["phase"]: phase for phase in json.loads(result.stdout)["phases"]}

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_compressed_phase_still_matches_without_exposing_cpu_numbers(self):
        call_id = "a" * 32
        trace = (
            ftrace_stats(1, counters=((3, 10),))
            + event_bundle([
                switch(1000, 0, 123),
                marker(1500, f"B|42|trollm/{call_id}/prefill"),
                marker(1900, "E|42"),
                switch(2000, 123, 0),
            ])
            + ftrace_stats(2, counters=((3, 11),))
        )
        compressed = msg(1, msg(50, zlib.compress(trace)))
        plain = self.analyze_sched_fixture(trace, call_id)["prefill"]
        default = self.analyze_sched_fixture(compressed, call_id, flags=())["prefill"]
        measured = self.analyze_sched_fixture(compressed, call_id)["prefill"]
        self.assertEqual(default["status"], "matched")
        self.assertEqual(default["slices"][0]["durationNs"], 400)
        self.assertEqual(plain["slices"], default["slices"])
        self.assertEqual(measured["slices"], default["slices"])
        self.assertNotIn("cpuScheduling", default)
        self.assertEqual(plain["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("trace_loss_reported"),
            "knownProcessThreads": self.scheduling_measurement("trace_loss_reported"),
        })
        self.assertEqual(measured["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("unsupported_trace_format"),
            "knownProcessThreads": self.scheduling_measurement("unsupported_trace_format"),
        })

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_scheduling_clips_intervals_and_distinguishes_known_process_cpu(self):
        call_id = "a" * 32
        trace = (
            process_threads((123, 42), (124, 42), (125, 43), (126, 42), (127, 43))
            + event_bundle([
                switch(1000, 0, 123),
                marker(1400, f"B|42|trollm/{call_id}/call"),
                marker(1500, f"B|42|trollm/{call_id}/prefill"),
                switch(2000, 123, 125),
                switch(3000, 125, 123),
                marker(3400, "E|42"),
                marker(3500, "E|42"),
                marker(3600, f"B|42|trollm/{call_id}/prepare"),
                marker(3600, "E|42"),
                switch(3800, 123, 0),
            ])
            + event_bundle([switch(1100, 0, 124), switch(3900, 124, 0)], cpu=1)
            + event_bundle([switch(1400, 0, 126), switch(1500, 126, 0),
                            switch(3400, 0, 126), switch(3700, 126, 0)], cpu=2)
            + event_bundle([switch(1100, 0, 127), switch(3900, 127, 0)], cpu=3)
        )
        phases = self.analyze_sched_fixture(trace, call_id)
        self.assertEqual(phases["prefill"]["slices"][0]["durationNs"], 1900)
        self.assertEqual(phases["prefill"]["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("observed", 900, 2),
            "knownProcessThreads": self.scheduling_measurement("observed", 2800, 3),
        })
        self.assertEqual(phases["call"]["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("observed", 1100, 2),
            "knownProcessThreads": self.scheduling_measurement("observed", 3400, 5),
        })
        self.assertEqual(phases["prepare"]["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("empty_window"),
            "knownProcessThreads": self.scheduling_measurement("empty_window"),
        })
        self.assertNotIn("cpuScheduling", phases["decode"])

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_scheduling_distinguishes_open_tail_and_missing_process_association(self):
        call_id = "a" * 32
        trace = event_bundle([
            switch(1000, 0, 123),
            marker(1500, f"B|0|trollm/{call_id}/prefill"),
            marker(1900, "E"),
            switch(2000, 123, 0),
            switch(2100, 0, 123),
            marker(2500, f"B|0|trollm/{call_id}/decode"),
            marker(3000, "E"),
        ])
        phases = self.analyze_sched_fixture(trace, call_id)
        self.assertEqual(phases["prefill"]["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("observed", 400, 1),
            "knownProcessThreads": self.scheduling_measurement("process_unavailable"),
        })
        self.assertEqual(phases["decode"]["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("no_closed_overlap"),
            "knownProcessThreads": self.scheduling_measurement("process_unavailable"),
        })

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_scheduling_withholds_inconsistent_thread_totals(self):
        call_id = "a" * 32
        trace = (
            event_bundle([
                switch(1000, 0, 123),
                marker(1100, f"B|42|trollm/{call_id}/prefill"),
                switch(1400, 123, 0),
                marker(3000, "E|42"),
            ])
            + event_bundle([switch(1200, 0, 123), switch(1500, 123, 0)], cpu=1)
        )
        phases = self.analyze_sched_fixture(trace, call_id)
        self.assertEqual(phases["prefill"]["cpuScheduling"], {
            "markerThread": self.scheduling_measurement("inconsistent_intervals"),
            "knownProcessThreads": self.scheduling_measurement("inconsistent_intervals"),
        })

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_scheduling_withholds_totals_on_known_loss_or_switch_mismatch(self):
        call_id = "a" * 32
        trace = event_bundle([
            switch(1000, 0, 123),
            marker(1500, f"B|42|trollm/{call_id}/prefill"),
            marker(1900, "E|42"),
            switch(2000, 123, 0),
        ])
        discarded = msg(1, msg(35, msg(1, scalar(18, 2))))
        later_omission = msg(1, msg(35, msg(1, b"")))
        lost_ftrace = msg(1, msg(1, scalar(1, 1) + scalar(3, 1)))
        mismatched = event_bundle([switch(1100, 0, 124), switch(2100, 125, 0)], cpu=1)
        for suffix in (discarded, discarded + later_omission, lost_ftrace, mismatched):
            with self.subTest(suffix=suffix):
                phases = self.analyze_sched_fixture(trace + suffix, call_id)
                self.assertEqual(phases["prefill"]["status"], "matched")
                self.assertEqual(phases["prefill"]["cpuScheduling"], {
                    "markerThread": self.scheduling_measurement("trace_loss_reported"),
                    "knownProcessThreads": self.scheduling_measurement("trace_loss_reported"),
                })

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_scheduling_preserves_observations_when_independent_profiling_loses_samples(self):
        call_id = "a" * 32
        trace = event_bundle([
            switch(1000, 0, 123),
            marker(1500, f"B|42|trollm/{call_id}/prefill"),
            marker(1900, "E|42"),
            switch(2000, 123, 0),
        ])
        # PerfSample.cpu = 1, PerfSample.kernel_records_lost = 7.
        simpleperf_loss = msg(1, scalar(8, 22) + msg(66, scalar(1, 1) + scalar(17, 7)))
        # FtraceStats.phase start/end, KprobeStats.misses increments by 1.
        kprobe_start = msg(1, msg(34, scalar(1, 1) + msg(10, scalar(2, 12))))
        kprobe_end = msg(1, msg(34, scalar(1, 2) + msg(10, scalar(2, 13))))
        for captured in (trace + simpleperf_loss, kprobe_start + trace + kprobe_end):
            with self.subTest(captured=captured):
                phases = self.analyze_sched_fixture(captured, call_id)
                self.assertEqual(phases["prefill"]["cpuScheduling"], {
                    "markerThread": self.scheduling_measurement("observed", 400, 1),
                    "knownProcessThreads": self.scheduling_measurement("observed", 400, 1),
                })

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_phase_metrics_use_sticky_ftrace_cpu_deltas_and_match_streams(self):
        trace = (
            event_bundle([switch(1000000, 0, 123), switch(110000000, 123, 0)])
            + rail_packet(10, descriptors=((0, b"private rail"),))
            + rail_packet(70, readings=((0, 35, 25), (0, 60, 50)))
        )
        begin = ftrace_stats(1, counters=((3, 10), (4, 0), (8, 0)))
        raised = ftrace_stats(2, counters=((3, 11), (4, 0), (8, 0)))
        flat = ftrace_stats(2, counters=((3, 10), (4, 0), (8, 0)))
        for description, snapshots, loss in (
            ("earlier positive then partial end", begin + raised + ftrace_stats(2), True),
            ("earlier positive then flat pair", begin + raised + begin + flat, True),
            ("historical only", begin + flat, False),
            ("missing baseline", raised, False),
            ("different CPU", begin + ftrace_stats(2, cpu=1, counters=((3, 11),)), False),
            ("different writer", begin + ftrace_stats(2, sequence=2, counters=((3, 11),)), False),
        ):
            with self.subTest(case=description):
                phase = self.analyze_rail_fixture(trace + snapshots, flags=("--rail-energy", "--cpu-scheduling"))["decode"]
                if loss:
                    self.assertEqual(phase["cpuScheduling"]["markerThread"],
                                     self.scheduling_measurement("trace_loss_reported"))
                    self.assertEqual(phase["railEnergy"]["status"], "trace_loss_reported")
                    self.assertIsNone(phase["railEnergy"]["rails"][0]["energyDeltaUj"])
                else:
                    self.assertEqual(phase["cpuScheduling"]["markerThread"],
                                     self.scheduling_measurement("observed", 50000000, 1))
                    self.assertEqual(phase["railEnergy"]["rails"][0]["energyDeltaUj"], 25)

    def analyze_rail_fixture(self, trace, *, flags=("--rail-energy",)):
        call_id = "a" * 32
        self.output.write_bytes(trace + event_bundle([
            marker(30000000, f"B|42|trollm/{call_id}/decode"),
            marker(80000000, "E|42"),
            marker(90000000, f"B|42|trollm/{call_id}/prepare"),
            marker(95000000, "E|42"),
            marker(96000000, f"B|42|trollm/{call_id}/call"),
            marker(97000000, f"B|42|trollm/{call_id}/prefill"),
            marker(98000000, "E|42"),
            marker(99000000, f"B|42|trollm/{call_id}/prefill"),
            marker(100000000, "E|42"),
        ]))
        diagnostic_path = self.output.parent / "diagnostic.json"
        diagnostic_path.write_bytes(checkpoint([{"seq": 4, "diagnostics": {"traceCallId": call_id}}]))
        result = subprocess.run(
            [sys.executable, perfetto.__file__, "analyze", *flags,
             "--trace", self.output, "--checkpoint", diagnostic_path,
             "--trace-processor", os.environ["TROLLM_TRACE_PROCESSOR"]],
            check=True, capture_output=True, text=True, timeout=65,
        )
        for private in ("private rail", "private subsystem", str(self.output), "power.rails."):
            self.assertNotIn(private, result.stdout)
            self.assertNotIn(private, result.stderr)
        return {phase["phase"]: phase for phase in json.loads(result.stdout)["phases"]}

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_rail_energy_matches_measurement_times_and_phase_boundaries(self):
        trace = msg(1, msg(33, scalar(3, 50000)))
        trace += rail_packet(5, descriptors=(
            (0, b"private rail A"),
            (1, b"private rail B"),
            (2, b"private rail C"),
            (3, b"private rail D"),
            (4, b"private rail E"),
        ), session=None)
        trace += rail_packet(100, readings=(
            (0, 29, None), (0, 30, 101), (0, 50, 111), (0, 50, 111), (0, 80, 128), (0, 81, 800),
            (1, 40, 17),
            (2, 45, 0), (2, 60, 0),
            (3, 81, 966),
            (4, 50, (1 << 53) - 7), (4, 55, (1 << 53) - 1),
        ), session=None)
        trace += rail_packet(45000, readings=((0, 45000, 900),), session=None)
        phases = self.analyze_rail_fixture(trace)
        self.assertEqual(phases["decode"]["railEnergy"], {"status": "observed", "rails": [
            {"trackId": 0, "status": "observed", "sampleCount": 4, "firstSampleNs": 30000000,
             "lastSampleNs": 80000000, "coveredNs": 50000000, "energyDeltaUj": 27},
            {"trackId": 1, "status": "single_sample_time", "sampleCount": 1, "firstSampleNs": 40000000,
             "lastSampleNs": 40000000, "coveredNs": None, "energyDeltaUj": None},
            {"trackId": 2, "status": "observed", "sampleCount": 2, "firstSampleNs": 45000000,
             "lastSampleNs": 60000000, "coveredNs": 15000000, "energyDeltaUj": 0},
            {"trackId": 4, "status": "observed", "sampleCount": 2, "firstSampleNs": 50000000,
             "lastSampleNs": 55000000, "coveredNs": 5000000, "energyDeltaUj": 6},
        ]})
        self.assertEqual(phases["prepare"]["railEnergy"], {"status": "no_rail_samples", "rails": []})
        self.assertEqual(phases["prefill"]["status"], "ambiguous")
        self.assertEqual(phases["call"]["status"], "unfinished")
        self.assertEqual([phase for phase, report in phases.items() if "railEnergy" in report],
                         ["decode", "prepare"])
        self.assertNotIn("cpuScheduling", phases["decode"])
        for phase in self.analyze_rail_fixture(trace, flags=()).values():
            self.assertNotIn("railEnergy", phase)
        both = self.analyze_rail_fixture(trace, flags=("--rail-energy", "--cpu-scheduling"))
        self.assertEqual(both["decode"]["railEnergy"], phases["decode"]["railEnergy"])
        self.assertIn("cpuScheduling", both["decode"])

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_rail_energy_withholds_unusable_deltas(self):
        descriptors = rail_packet(10, descriptors=((0, b"private rail"),))
        for status, readings in [
            ("single_sample_time", ((0, 35, 7), (0, 35, 7))),
            ("conflicting_samples", ((0, 35, 7), (0, 35, 8), (0, 60, 50))),
            ("counter_reset", ((0, 35, 7), (0, 40, 3), (0, 60, 50))),
            ("missing_energy", ((0, 35, None), (0, 60, 50))),
            ("unsafe_precision", ((0, 35, (1 << 53) + 1), (0, 60, (1 << 64) - 1))),
        ]:
            with self.subTest(status=status):
                trace = descriptors + rail_packet(70, readings=readings)
                report = self.analyze_rail_fixture(trace)["decode"]["railEnergy"]
                self.assertEqual(report["status"], "no_usable_delta")
                self.assertEqual(len(report["rails"]), 1)
                rail = report["rails"][0]
                self.assertEqual(rail["status"], status)
                self.assertEqual(rail["sampleCount"], len(readings))
                self.assertIsNone(rail["energyDeltaUj"])

        readings = ((0, 35, 25), (0, 60, 50))
        for trace in (
            descriptors + rail_packet(70, readings=readings, extra=scalar(42, 1)),
            descriptors + rail_packet(70, readings=readings)
            + msg(1, msg(35, msg(1, scalar(18, 1))))  # Explicit chunk discard.
            + msg(1, msg(35, msg(1, b""))),  # Later snapshot omits the counter.
        ):
            with self.subTest(trace=trace):
                report = self.analyze_rail_fixture(trace)["decode"]["railEnergy"]
                self.assertEqual(report, {"status": "trace_loss_reported", "rails": [
                    {"trackId": 0, "status": "trace_loss_reported", "sampleCount": 2,
                     "firstSampleNs": 35000000, "lastSampleNs": 60000000, "coveredNs": 25000000,
                     "energyDeltaUj": None},
                ]})

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_rail_energy_withholds_ambiguous_identity_and_invalid_timestamps(self):
        descriptors = rail_packet(10, descriptors=((0, b"private rail"),))
        readings = ((0, 35, 25), (0, 60, 50))
        samples = rail_packet(70, readings=readings)
        for trace, status in [
            (b"", "no_rail_samples"),
            (descriptors, "no_rail_samples"),
            (descriptors + rail_packet(70, readings=((0, None, 25), (0, 60, 50))), "invalid_rail_samples"),
            (descriptors + samples + rail_packet(71, descriptors=((1, b"private rail"),)),
             "unsupported_rail_identity"),
            (descriptors + samples + rail_packet(71, descriptors=((0, b"new private rail"),)),
             "unsupported_rail_identity"),
            (descriptors + rail_packet(70, readings=readings, sequence=2),
             "unsupported_rail_identity"),
            (descriptors + rail_packet(70, readings=readings, session=91),
             "unsupported_rail_identity"),
            (descriptors + samples + rail_packet(71, readings=readings, extra=scalar(98, 10)),
             "unsupported_rail_identity"),
        ]:
            with self.subTest(status=status, trace=trace):
                self.assertEqual(self.analyze_rail_fixture(trace)["decode"]["railEnergy"],
                                 {"status": status, "rails": []})

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_rail_energy_refuses_concatenated_sparse_legacy_streams(self):
        descriptor = ((0, b"private rail"),)
        first = rail_packet(40, descriptors=descriptor, readings=((0, 35, 100),), session=None)
        second = rail_packet(70, descriptors=descriptor, readings=((0, 60, 9000),), session=None)
        for fragment in (first, second):
            report = self.analyze_rail_fixture(fragment)["decode"]["railEnergy"]
            self.assertEqual(report["status"], "no_usable_delta")
            self.assertEqual(report["rails"][0]["status"], "single_sample_time")
            self.assertIsNone(report["rails"][0]["energyDeltaUj"])
        joined = self.analyze_rail_fixture(first + second)["decode"]["railEnergy"]
        self.assertEqual(joined, {"status": "unsupported_rail_identity", "rails": []})

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_rail_energy_accepts_exact_descriptor_replay_after_incremental_reset(self):
        descriptor = ((0, b"private rail"),)
        # A producer can emit the reset separately from its first replayed
        # descriptors. Both reset and replay must belong to the same writer.
        reset = msg(1, scalar(8, 45000000) + scalar(10, 1) + scalar(13, 1))
        first = rail_packet(40, descriptors=descriptor, readings=((0, 35, 100),))
        second = rail_packet(70, descriptors=descriptor, readings=((0, 60, 127),))
        report = self.analyze_rail_fixture(first + reset + second)["decode"]["railEnergy"]
        self.assertEqual(report["status"], "observed")
        self.assertEqual(report["rails"][0]["energyDeltaUj"], 27)
        wrong_writer_reset = msg(1, scalar(8, 45000000) + scalar(10, 2) + scalar(13, 1))
        changed = rail_packet(70, descriptors=((0, b"private rail renamed"),), readings=((0, 60, 127),))
        for context, trace in [
            ("unexplained replay", first + second),
            ("different writer reset", first + wrong_writer_reset + second),
            ("descriptor redefinition", first + reset + changed),
        ]:
            with self.subTest(context=context):
                report = self.analyze_rail_fixture(trace)["decode"]["railEnergy"]
                self.assertEqual(report, {"status": "unsupported_rail_identity", "rails": []})

    def test_legacy_rail_replay_rejects_ambiguous_provenance_and_epochs(self):
        descriptors = ((0, b"private rail A"), (1, b"private rail B"))
        header = legacy_rail_header()
        first = rail_packet(20, descriptors=descriptors,
                            readings=((0, 20, 100), (1, 40, 100)), session=None)
        reset = msg(1, scalar(10, 1) + scalar(13, 1))
        second = rail_packet(50, descriptors=descriptors,
                             readings=((0, 50, 9000), (1, 55, 9010)), session=None)
        duplicate_uuid = msg(1, msg(89, scalar(1, 100) + scalar(2, 200)))
        config_packet, uuid_packet = perfetto.messages(header, 1)
        for case, trace in (
            ("header absent", first + reset + second),
            ("header after first rail", first + header + reset + second),
            ("uuid absent", legacy_rail_header(trace_uuid=None) + first + reset + second),
            ("zero uuid", legacy_rail_header(config_uuid=None, trace_uuid=(0, 0)) + first + reset + second),
            ("mismatched uuid", legacy_rail_header(trace_uuid=(1, 200)) + first + reset + second),
            ("duplicate uuid", header + first + reset + second + duplicate_uuid),
            ("duplicate config", header + first + reset + second + header),
            ("config and uuid in one packet", msg(1, config_packet + uuid_packet) + first + reset + second),
            ("unrecognized payload alongside config", msg(1, config_packet + msg(11, b""))
             + msg(1, uuid_packet) + first + reset + second),
            ("unrecognized payload alongside clock", header + first + reset + second
             + msg(1, msg(6, scalar(2, 6)) + msg(11, b""))),
            ("unrecognized payload alongside replay", header + first + reset
             + rail_packet(50, descriptors=descriptors, readings=((0, 50, 9000),),
                           session=None, extra=msg(11, b""))),
            ("rails not configured", legacy_rail_header(collect_rails=0) + first + reset + second),
            ("reset absent", header + first + second),
            ("foreign reset", header + first + msg(1, scalar(10, 2) + scalar(13, 1)) + second),
            ("writer exceeds uint32", header
             + rail_packet(20, descriptors=descriptors, readings=((0, 20, 100),), session=None, sequence=(1 << 32) + 1)
             + reset + second),
            ("malformed deprecated reset", header + first + msg(1, scalar(10, 1) + scalar(41, 2)) + second),
            ("multiple resets", header + first + reset + reset + second),
            ("dangling reset", header + first + reset + second + reset),
            ("replay unknown", header + first + reset
             + rail_packet(50, readings=((0, 50, 9000),), session=None) + second),
            ("replay unknown after deprecated reset", header + first + msg(1, scalar(10, 1) + scalar(41, 1))
             + rail_packet(50, readings=((0, 50, 9000),), session=None)),
            ("replay incomplete", header + first + reset
             + rail_packet(50, descriptors=descriptors[:1], readings=((0, 50, 9000),), session=None)),
            ("replay duplicate", header + first + reset
             + rail_packet(50, descriptors=descriptors + descriptors[:1], session=None)),
            ("replay changed", header + first + reset
             + rail_packet(50, descriptors=((0, b"private rail C"), descriptors[1]), session=None)),
            ("replay without samples", header + first + reset
             + rail_packet(50, descriptors=descriptors, session=None)),
            ("equal time on another rail", header + first + reset
             + rail_packet(50, descriptors=descriptors, readings=((0, 40, 9000),), session=None)),
            ("backdated time after initially valid replay", header + first + reset + second
             + rail_packet(70, readings=((0, 39, 9020),), session=None)),
            ("malformed replay payload", header + first + reset
             + msg(1, scalar(10, 1) + msg(40, scalar(1, 1))) + second),
        ):
            with self.subTest(case=case):
                self.assertEqual(perfetto.raw_rail_samples(trace)[0], "unsupported_rail_identity")
        for case, trace in (
            ("backdated packet", header + first + reset + second
             + rail_packet(45, readings=((0, 60, 9050),), session=None)),
            ("timestamped reset before previous packet", header + first
             + msg(1, scalar(8, 19000000) + scalar(10, 1) + scalar(13, 1)) + second),
            ("timestamped reset after the replay packet", header + first
             + msg(1, scalar(8, 51000000) + scalar(10, 1) + scalar(13, 1)) + second),
            ("power packet with non-boot clock", header + first + reset + second
             + rail_packet(60, readings=((0, 60, 9050),), session=None, extra=scalar(58, 3))),
            ("writer clock defaults", header + first
             + msg(1, scalar(10, 1) + msg(59, scalar(58, 3))) + reset + second),
            ("scaled boot-time clock", header + first + reset + second
             + msg(1, msg(6, msg(1, scalar(1, 6) + scalar(4, 1000))))),
        ):
            with self.subTest(case=case):
                self.assertEqual(perfetto.raw_rail_samples(trace)[0], "invalid_rail_samples")

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_legacy_rail_energy_is_bounded_to_one_epoch(self):
        descriptor = ((0, b"private rail"),)
        initial = legacy_rail_header() + trace_clock(perfetto.BOOTTIME_CLOCK_ID)
        reset = msg(1, scalar(10, 1) + scalar(13, 1))
        first = rail_packet(30, descriptors=descriptor, readings=((0, 30, 100),), session=None)
        first += rail_packet(80, readings=((0, 80, 127),), session=None)
        second = rail_packet(90, descriptors=descriptor, readings=((0, 90, 5),), session=None)
        second += rail_packet(95, readings=((0, 95, 8),), session=None)
        for reset_packet in (reset, msg(1, scalar(10, 1) + scalar(41, 1))):
            with self.subTest(reset_packet=reset_packet):
                phases = self.analyze_rail_fixture(initial + first + reset_packet + second)
                self.assertEqual(phases["decode"]["railEnergy"]["rails"][0]["energyDeltaUj"], 27)
                self.assertEqual(phases["prepare"]["railEnergy"]["rails"][0]["energyDeltaUj"], 3)
        boot = trace_clock(perfetto.BOOTTIME_CLOCK_ID)
        monotonic = trace_clock(3)
        duplicate_primary = msg(1, msg(6, msg(1, scalar(1, 6) + scalar(2, 1000000))
                                       + scalar(2, 3) + scalar(2, 6)))
        for extra in (b"", monotonic, boot + monotonic, monotonic + boot, duplicate_primary):
            with self.subTest(extra=extra):
                report = self.analyze_rail_fixture(legacy_rail_header() + extra + first + reset + second)
                self.assertEqual(report["decode"]["railEnergy"], {"status": "invalid_rail_samples", "rails": []})
        for option in (scalar(3, 1), scalar(4, 2)):  # Incremental or scaled BOOTTIME.
            with self.subTest(option=option):
                clock = msg(1, scalar(1, (1 << 32) + perfetto.BOOTTIME_CLOCK_ID)
                            + scalar(2, 90000000) + option)
                snapshot = msg(1, msg(6, clock + scalar(2, perfetto.BOOTTIME_CLOCK_ID)))
                report = self.analyze_rail_fixture(initial + first + reset + second + snapshot)
                self.assertEqual(report["decode"]["railEnergy"], {"status": "invalid_rail_samples", "rails": []})

        first = rail_packet(50, descriptors=descriptor, readings=((0, 35, 100), (0, 45, 110)), session=None)
        for second_readings in (((0, 60, 9000),), ((0, 85, 9000),), ((0, 60, 90),)):
            with self.subTest(second_readings=second_readings):
                second = rail_packet(100, descriptors=descriptor,
                                     readings=second_readings + ((0, 100, 9020),), session=None)
                phases = self.analyze_rail_fixture(initial + first + reset + second)
                report = phases["decode"]["railEnergy"]
                self.assertEqual(report["status"], "outside_rail_epoch")
                self.assertEqual(report["rails"][0]["status"], "outside_rail_epoch")
                self.assertIsNone(report["rails"][0]["energyDeltaUj"])
                self.assertIsNone(report["rails"][0]["coveredNs"])

        pending_gap = rail_packet(100, descriptors=descriptor, readings=((0, 100, 9000),), session=None)
        phases = self.analyze_rail_fixture(initial + first + reset + pending_gap)
        self.assertEqual(phases["prepare"]["railEnergy"], {"status": "outside_rail_epoch", "rails": []})
        lost = msg(1, msg(35, msg(1, scalar(18, 1))))
        phases = self.analyze_rail_fixture(initial + first + reset + pending_gap + lost)
        report = phases["decode"]["railEnergy"]
        self.assertEqual(report["status"], "trace_loss_reported")
        self.assertIsNone(report["rails"][0]["energyDeltaUj"])

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_legacy_rail_energy_excludes_cached_times_outside_writer_packets(self):
        header = legacy_rail_header() + trace_clock(perfetto.BOOTTIME_CLOCK_ID)
        descriptor = ((0, b"private rail"),)
        first = rail_packet(20, descriptors=descriptor, readings=((0, 20, 10), (0, 25, 12)), session=None)
        second = rail_packet(90, descriptors=descriptor,
                             readings=((0, 35, 100), (0, 75, 1099), (0, 90, 1199)), session=None)
        second += rail_packet(95, readings=((0, 95, 1201),), session=None)
        for reset_time in (b"", scalar(8, 85000000)):
            reset = msg(1, reset_time + scalar(10, 1) + scalar(13, 1))
            with self.subTest(reset_time=reset_time):
                phases = self.analyze_rail_fixture(header + first + reset + second)
                self.assertEqual(phases["decode"]["railEnergy"]["status"], "outside_rail_epoch")
                self.assertIsNone(phases["decode"]["railEnergy"]["rails"][0]["energyDeltaUj"])
                self.assertEqual(phases["prepare"]["railEnergy"]["rails"][0]["energyDeltaUj"], 2)

        first = rail_packet(25, descriptors=descriptor, readings=((0, 20, 10),), session=None)
        first += rail_packet(27, readings=((0, 35, 100), (0, 80, 1099)), session=None)
        reset = msg(1, scalar(10, 1) + scalar(13, 1))
        second = rail_packet(90, descriptors=descriptor, readings=((0, 90, 1199),), session=None)
        second += rail_packet(95, readings=((0, 95, 1201),), session=None)
        phases = self.analyze_rail_fixture(header + first + reset + second)
        self.assertEqual(phases["decode"]["railEnergy"]["status"], "outside_rail_epoch")
        self.assertIsNone(phases["decode"]["railEnergy"]["rails"][0]["energyDeltaUj"])
        self.assertEqual(phases["prepare"]["railEnergy"]["rails"][0]["energyDeltaUj"], 2)

    @unittest.skipUnless(os.environ.get("TROLLM_TRACE_PROCESSOR"), "needs a local Perfetto binary")
    def test_real_rail_energy_ignores_unrelated_perf_sample_loss(self):
        trace = rail_packet(70, descriptors=((0, b"private rail"),), readings=((0, 35, 100), (0, 60, 127)))
        trace += msg(1, scalar(8, 50000000) + msg(66, scalar(1, 1) + scalar(17, 7)))
        report = self.analyze_rail_fixture(trace)["decode"]["railEnergy"]
        result = perfetto.run_trace_query(
            Path(os.environ["TROLLM_TRACE_PROCESSOR"]), self.output,
            "SELECT value FROM stats WHERE name = 'perf_cpu_lost_records' AND value > 0",
        )
        self.assertIn(b"\n7\n", result)
        self.assertEqual(report["status"], "observed")
        self.assertEqual(report["rails"][0]["energyDeltaUj"], 27)


if __name__ == "__main__":
    unittest.main()
