#!/usr/bin/env python3
"""Record bounded Android lab traces and match model phases to diagnostic receipts."""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import csv
from datetime import datetime, timezone
import hashlib
import io
from itertools import accumulate, chain, pairwise
import json
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
import sys
import tempfile
import time
from uuid import UUID

if __package__:
    from . import phase_metrics, protocol
else:
    import phase_metrics
    import protocol


MIB = 1024 * 1024
FTRACE = b"linux.ftrace"
POWER = b"android.power"
SYS_STATS = b"linux.sys_stats"
CHECKPOINT = "trollm.android-diagnostic.v1"
FROZEN_RESULTS = "trollm.frozen-call-results.v1"
FROZEN_SCOPE = "frozen_model_calls_and_local_trace"
FROZEN_RUNTIMES = {"llamaCpp": "llama.cpp", "bitnet": "bitnet-i2s"}
FROZEN_FINISHES = ("stop", "length", "timeout", "grammar_reject", "generate_error", "unsupported-bitnet-grammar")
RSS_EVENTS = (b"kmem/rss_stat", b"synthetic/rss_stat_throttled")
MODEL_EVENTS = {
    b"ftrace/print": "modelPhaseBegins",
    b"power/cpu_frequency": "cpuFrequencyChanges",
    b"thermal/thermal_temperature": "thermalTemperature",
}
# TraceStats.BufferStats counters for chunks/bytes overwritten, patch failures,
# ABI violations, chunks discarded, writer packet loss, and oversized drops.
BUFFER_LOSS_FIELDS = (3, 13, 6, 9, 18, 19, 22)
# TracePacket.compressed_packets and zstd_compressed_packets.
COMPRESSED_PACKET_FIELDS = (50, 133)
PHASES_BY_ID = {
    "tracePreparationId": ("verify", "load"),
    "traceCallId": ("prepare", "prefill", "decode"),
}
PHASES = (*PHASES_BY_ID["tracePreparationId"], *PHASES_BY_ID["traceCallId"], "call")
TRACE_ID = re.compile(r"[0-9a-f]{32}")
PHASE_NAME = re.compile(rb"trollm/([0-9a-f]{32})/(" + b"|".join(p.encode() for p in PHASES) + rb")")
ATRACE_BEGIN = re.compile(rb"B\|[0-9]+\|" + PHASE_NAME.pattern + rb"\n?")
MAX_ROWS = 16384
MAX_RECEIPTS = 128
MAX_SCHED_ROWS = 250000
MAX_FTRACE_CPU_BASELINES = 4096
MAX_RAIL_TRACKS = 257  # Perfetto imports HAL indices 0 through 256.
MAX_RAIL_NAME_BYTES = 256
MAX_RAIL_SAMPLES = 32768
MAX_RAIL_REPORT_ROWS = 16384
MAX_RAIL_WINDOW_SAMPLES = 500000
MAX_TRACE_SEQUENCES = 4096
MAX_EXACT_COUNTER = (1 << 53) - 1
NS_PER_MS = 1000000
BOOTTIME_CLOCK_ID = 6
# Trace Processor indicators shared by phase measurements. Source-specific
# loss counters (for example lost profiling records) have their own scope.
# Raw ftrace CPU stats are paired below because SQL deltas lack writer identity.
PHASE_CONTINUITY_LOSS_SQL = """
    (severity = 'data_loss' AND name GLOB 'traced_buf_*')
    OR name GLOB 'clock_sync_failure*'
    OR name IN ('traced_buf_bytes_overwritten', 'traced_buf_chunks_discarded',
                'traced_buf_chunks_overwritten', 'traced_final_flush_failed',
                'traced_flushes_failed', 'long_trace_mode_bytes_overwritten',
                'previous_packet_dropped_missing_sequence_id',
                'incremental_state_cleared_missing_sequence_id', 'ftrace_cpu_has_data_loss',
                'ftrace_bundle_tokenizer_errors',
                'systrace_parse_failure', 'misplaced_end_event',
                'trace_sorter_negative_timestamp_dropped', 'sorter_push_event_out_of_order')
"""


class TraceError(ValueError):
    pass


def adb_bytes(adb, operation, arguments, *, timeout, limit, config=b""):
    """Read binary stdout with both a deadline and a hard host-side byte cap."""
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        [*adb, "shell", "-T", "perfetto", *arguments],
        stdin=subprocess.PIPE if config else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process, selectors.DefaultSelector() as selector:
        try:
            if config:
                # The fixed config fits into the empty Linux/macOS stdin pipe.
                process.stdin.write(config)
                process.stdin.close()
            selector.register(process.stdout, selectors.EVENT_READ)
            data = bytearray()
            while selector.select(max(0, deadline - time.monotonic())):
                chunk = os.read(process.stdout.fileno(), min(65536, limit - len(data) + 1))
                if not chunk:
                    if process.wait(timeout=max(0, deadline - time.monotonic())):
                        raise TraceError(f"Perfetto {operation} failed (ADB exit {process.returncode})")
                    return data
                data.extend(chunk)
                if len(data) > limit:
                    raise TraceError(f"Perfetto {operation} exceeded the byte limit")
                if time.monotonic() >= deadline:
                    break
            raise TraceError(f"Perfetto {operation} timed out")
        except subprocess.TimeoutExpired:
            raise TraceError(f"Perfetto {operation} timed out") from None
        except BrokenPipeError:
            raise TraceError(f"Perfetto {operation} closed ADB input early") from None
        finally:
            if process.poll() is None:
                process.kill()


def read_varint(data, offset):
    value = 0
    for shift in range(0, 70, 7):
        if offset == len(data):
            break
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128 and value < 1 << 64:
            return value, offset
    raise TraceError("Invalid Perfetto protobuf varint")


def proto_fields(data):
    """Read only Perfetto's protobuf wire envelope, skipping unneeded fields."""
    offset = 0
    while offset < len(data):
        tag, offset = read_varint(data, offset)
        number, wire = tag >> 3, tag & 7
        if not 0 < number < 1 << 29:
            raise TraceError("Invalid Perfetto protobuf field")
        if wire == 0:
            value, offset = read_varint(data, offset)
        else:
            if wire == 2:
                size, offset = read_varint(data, offset)
            elif wire in (1, 5):
                size = 8 if wire == 1 else 4
            else:
                raise TraceError("Unsupported Perfetto protobuf wire type")
            if size > len(data) - offset:
                raise TraceError("Truncated Perfetto protobuf")
            value = data[offset:offset + size]
            offset += size
        yield number, wire, value


def messages(data, field):
    return (value for number, wire, value in proto_fields(data) if number == field and wire == 2)


def registered_sources(service_state):
    # TracingServiceState.data_sources -> DataSource.ds_descriptor -> name.
    return {
        bytes(name)
        for source in messages(memoryview(service_state), 2)
        for descriptor in messages(source, 1)
        for name in messages(descriptor, 1)
    }


def ftrace_observation(raw, model_phases=False):
    # FtraceEvent.timestamp is independent of the nested event. A type tag
    # alone cannot substantiate a context switch or an RSS reading.
    timestamp = False
    observed = None
    for field, wire, payload in proto_fields(raw):
        if field == 1 and wire == 0:
            timestamp = True
        if wire == 2 and (field in (4, 313, 359) or (model_phases and field in (3, 11, 341))):
            scalars = {n for n, kind, _ in proto_fields(payload) if kind == 0}
            if field == 4 and {2, 6} <= scalars:  # prev_pid, next_pid
                observed = "schedSwitch"
            elif field == 313 and {1, 2} <= scalars:  # kmem/rss_stat: member, size
                observed = "rssStat"
            elif field == 359 and {2, 4} <= scalars:  # synthetic/rss_stat_throttled: member, size
                observed = "rssStat"
            elif field == 11 and {1, 2} <= scalars:  # cpu_frequency: state, cpu_id
                observed = "cpuFrequencyChanges"
            elif field == 341 and {1, 2} <= scalars:  # thermal_temperature: id, temp
                observed = "thermalTemperature"
            elif field == 3 and any(ATRACE_BEGIN.fullmatch(buf) for buf in messages(payload, 2)):
                observed = "modelPhaseBegins"
    return observed if timestamp else None


def trace_counts(trace, *, model_phases=False):
    # Trace.packet -> TracePacket. Inspect only the event kinds we request.
    counts = Counter()
    for packet in messages(memoryview(trace), 1):
        for number, wire, payload in proto_fields(packet):
            if wire != 2:
                continue
            if number == 1:  # TracePacket.ftrace_events
                for field, event_wire, value in proto_fields(payload):
                    if field == 3 and event_wire == 0 and value:  # FtraceEventBundle.lost_events
                        counts["ftraceBundlesReportingLoss"] += 1
                    if field == 2 and event_wire == 2:  # FtraceEventBundle.event
                        observation = ftrace_observation(value, model_phases)
                        if observation:
                            counts[observation] += 1
            elif number == 34:  # TracePacket.ftrace_stats
                for field, kind, event_name in proto_fields(payload):
                    if field in (6, 7) and kind == 2:
                        name = bytes(event_name)
                        if name in RSS_EVENTS:
                            counts["rssStatUnavailable"] += 1
                        elif model_phases and name in MODEL_EVENTS:
                            counts[MODEL_EVENTS[name] + "Unavailable"] += 1
                    if model_phases and field == 5 and kind == 2 and event_name:  # atrace_errors
                        counts["atraceWarnings"] += 1
            elif model_phases and number == 35:  # TracePacket.trace_stats
                # The latest snapshot is cumulative. A missing optional
                # counter leaves its total unknown, even after an earlier sample.
                discarded = []
                for buffer in messages(payload, 1):  # TraceStats.buffer_stats
                    fields = {n: value for n, kind, value in proto_fields(buffer) if kind == 0}
                    discarded.append(fields.get(18))  # BufferStats.chunks_discarded
                    if any(fields.get(field, 0) for field in BUFFER_LOSS_FIELDS):
                        # Later samples can omit a counter that reported loss.
                        counts["traceBufferLossObserved"] = 1
                if discarded and None not in discarded:
                    counts["bufferChunksDiscarded"] = sum(discarded)
                else:
                    counts.pop("bufferChunksDiscarded", None)
            elif model_phases and number in COMPRESSED_PACKET_FIELDS:
                counts["compressedTracePackets"] += 1
            elif model_phases and number == 7:  # TracePacket.sys_stats
                for sample in messages(payload, 1):  # SysStats.meminfo
                    scalars = {n: value for n, kind, value in proto_fields(sample) if kind == 0}
                    if scalars.get(1) == 3 and 2 in scalars:  # MEMINFO_MEM_AVAILABLE
                        counts["availableMemory"] += 1
            elif number == 38:  # TracePacket.battery
                fields = {(field, kind) for field, kind, _ in proto_fields(payload)}
                if fields.intersection(((1, 0), (2, 5), (3, 0))):
                    counts["battery"] += 1
            elif number == 40:  # TracePacket.power_rails
                for sample in messages(payload, 2):  # PowerRails.energy_data
                    # Each energy sample names its rail, measurement time and cumulative energy.
                    scalars = {field for field, kind, _ in proto_fields(sample) if kind == 0}
                    if {1, 2, 3} <= scalars:
                        counts["powerRails"] += 1
    return counts


def ftrace_cpu_snapshot(stats):
    phase = None
    cpus = {}
    for field, wire, value in proto_fields(stats):
        if field == 1 and wire == 0:  # FtraceStats.phase
            phase = value
        elif field == 2 and wire == 2:  # FtraceStats.cpu_stats
            scalars = {n: v for n, kind, v in proto_fields(value) if kind == 0 and n in (1, 3, 4, 8)}
            cpu = scalars.get(1)
            if cpu is not None:
                if cpu in cpus:
                    cpus[cpu] = None  # Repeated CPU entries cannot identify one sample.
                    continue
                if len(cpus) >= MAX_FTRACE_CPU_BASELINES:
                    raise TraceError("Too many ftrace CPU stats in one snapshot")
                # FtraceCpuStats.overrun, commit_overrun and dropped_events.
                cpus[cpu] = tuple(scalars.get(n) for n in (3, 4, 8))
    return phase, cpus


def ftrace_stats_loss(trace):
    # Perfetto can emit a start/end pair per flush. Keep a witnessed increase
    # even if its final SQL delta is overwritten by a later partial snapshot.
    starts = {}
    baseline_count = 0
    for packet in messages(memoryview(trace), 1):
        snapshots = messages(packet, 34)  # TracePacket.ftrace_stats
        first_snapshot = next(snapshots, None)
        if first_snapshot is None:
            continue
        ids = {n: v for n, wire, v in proto_fields(packet) if wire == 0 and n in (10, 79, 98)}
        # TracePacket.machine_id and trusted_packet_sequence_id. Fall back to
        # the producer's trusted_pid when a legacy packet has no sequence ID.
        sequence = ids.get(10, 0)
        stream = ids.get(98, 0), sequence, 0 if sequence else ids.get(79, 0)
        for snapshot in chain((first_snapshot,), snapshots):
            phase, cpus = ftrace_cpu_snapshot(snapshot)
            if phase == 1:  # START_OF_TRACE
                baseline_count += len(cpus) - len(starts.pop(stream, {}))
                if baseline_count > MAX_FTRACE_CPU_BASELINES:
                    raise TraceError("Too many ftrace CPU stats baselines")
                if cpus:
                    starts[stream] = cpus
            elif phase == 2:  # END_OF_TRACE
                baseline = starts.get(stream, {})
                for cpu, end in cpus.items():
                    start = baseline.get(cpu)
                    if start is not None and end is not None and any(
                        before is not None and after is not None and after > before
                        for before, after in zip(start, end)
                    ):
                        return True
    return False


def phase_trace_loss(counts):
    return bool(counts["ftraceBundlesReportingLoss"] or counts["traceBufferLossObserved"]
                or counts["ftraceStatsLossObserved"])


def trace_config(duration, limit, power, *, application_id=None, sys_stats=False):
    # Keep headroom for service metadata. ADB output still has a hard host cap.
    model_events = ""
    if application_id is not None:
        model_events = "".join(f'      ftrace_events: "{name.decode()}"\n' for name in MODEL_EVENTS)
        model_events += f'      atrace_apps: "{application_id}"\n'
    config = f"""
duration_ms: {duration * 1000}
buffers {{ size_kb: {min(4096, limit // 1024 - 64)} fill_policy: DISCARD }}
data_sources {{
  config {{
    name: "linux.ftrace"
    ftrace_config {{
      ftrace_events: "sched/sched_switch"
      ftrace_events: "kmem/rss_stat"
{model_events}      throttle_rss_stat: true
      compact_sched {{ enabled: false }}
    }}
  }}
}}
"""
    if application_id is not None and sys_stats:
        config += """
data_sources {
  config {
    name: "linux.sys_stats"
    sys_stats_config {
      meminfo_period_ms: 500
      meminfo_counters: MEMINFO_MEM_AVAILABLE
    }
  }
}
"""
    if power:
        config += """
data_sources {
  config {
    name: "android.power"
    android_power_config {
      battery_poll_ms: 500
      battery_counters: BATTERY_COUNTER_CAPACITY_PERCENT
      battery_counters: BATTERY_COUNTER_CHARGE
      battery_counters: BATTERY_COUNTER_CURRENT
      collect_power_rails: true
    }
  }
}
"""
    return config.encode()


def publish_trace(output, trace):
    # A private staging file and atomic link keep existing files (including
    # symlinks) intact and only make the final name visible with complete bytes.
    fd, staged = tempfile.mkstemp(dir=output.parent, prefix=".trollm-perfetto-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(trace)
        os.link(staged, output)
    finally:
        os.unlink(staged)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def samples_report(counts, name, empty_status="no_samples"):
    count = counts[name]
    status = "unavailable" if counts[name + "Unavailable"] else empty_status
    return {"status": "observed" if count else status, "samples": count}


def capture(args):
    application_id = args.application_id
    if application_id is not None and not args.model_phases:
        raise TraceError("--application-id requires --model-phases")
    if args.model_phases:
        application_id = application_id or protocol.RC_DIAGNOSTIC_APPLICATION
        if application_id not in protocol.DIAGNOSTIC_APPLICATIONS:
            raise TraceError("Expected a known diagnostic application")
    output = args.output.absolute()
    if os.path.lexists(output):
        raise TraceError("The output file already exists")
    if not output.parent.is_dir():
        raise TraceError("The output directory must already exist")

    adb = [args.adb, "-s", args.serial]
    sources = registered_sources(adb_bytes(adb, "source query", ["--query-raw"], timeout=10, limit=MIB))
    if FTRACE not in sources:
        raise TraceError("The device did not advertise linux.ftrace")
    power = args.power and POWER in sources
    sys_stats = args.model_phases and SYS_STATS in sources
    limit = args.max_mib * MIB
    started = utc_now()
    trace = adb_bytes(adb, "capture", ["--txt", "-c", "-", "-o", "-"],
                      timeout=args.duration + 15, limit=limit,
                      config=trace_config(args.duration, limit, power,
                                          application_id=application_id, sys_stats=sys_stats))
    ended = utc_now()
    counts = trace_counts(trace, model_phases=args.model_phases)
    if not counts["schedSwitch"]:
        raise TraceError("The trace contained no sched_switch samples")
    publish_trace(output, trace)

    if power:
        power_status = "no_samples"
    else:
        power_status = "not_advertised" if args.power else "not_requested"
    report = {
        "scope": "whole_device",
        "hostCaptureStartedUtc": started,
        "hostCaptureEndedUtc": ended,
        "requestedDurationSeconds": args.duration,
        "maxBytes": limit,
        "traceBytes": len(trace),
        "traceSha256": hashlib.sha256(trace).hexdigest(),
        "ftraceBundlesReportingLoss": counts["ftraceBundlesReportingLoss"],
        "schedSwitch": {"status": "observed", "samples": counts["schedSwitch"]},
        "rssStat": samples_report(counts, "rssStat"),
        "battery": {"status": "observed" if power and counts["battery"] else power_status,
                    "samples": counts["battery"] if power else 0},
        "powerRails": {"status": "observed" if power and counts["powerRails"] else power_status,
                       "samples": counts["powerRails"] if power else 0},
        "hardwarePerformanceCounters": {"status": "unknown"},
    }
    if args.model_phases:
        report["atraceApp"] = application_id
        report["atraceWarningsPresent"] = bool(counts["atraceWarnings"])
        report["bufferChunksDiscarded"] = counts.get("bufferChunksDiscarded")
        for name in MODEL_EVENTS.values():
            report[name] = samples_report(counts, name)
        report["availableMemory"] = samples_report(
            counts, "availableMemory", "no_samples" if sys_stats else "not_advertised")
    return report


def read_local(path, limit):
    # Inspect the open handle. O_NONBLOCK prevents waiting on a named pipe
    # if the input path refers to one.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise TraceError("Expected a regular local input file")
        result = stream.read(limit + 1)
    if len(result) > limit:
        raise TraceError("Local input exceeded the byte limit")
    return result


def diagnostic_document(raw):
    try:
        return protocol.document(raw)
    except protocol.EvidenceError as error:
        raise TraceError(str(error)) from None
    except (ValueError, RecursionError):
        raise TraceError("Invalid Android diagnostic JSON") from None


def receipt_ids(raw):
    """Project only the receipt sequences and transient IDs used to join the trace."""
    return checkpoint_receipts(diagnostic_document(raw))


def diagnostic_application(document):
    device = document.get("device")
    application_id = device.get("applicationId") if isinstance(device, dict) else None
    if application_id not in protocol.DIAGNOSTIC_APPLICATIONS:
        raise TraceError("Expected a report from a known Android diagnostic application")
    return application_id


def checkpoint_receipts(checkpoint):
    if checkpoint.get("format") != CHECKPOINT:
        raise TraceError("Expected an Android diagnostic checkpoint")
    calls = checkpoint.get("modelCalls")
    if not isinstance(calls, list) or len(calls) > MAX_RECEIPTS:
        raise TraceError("Invalid Android diagnostic modelCalls")
    result = {}
    previous = 0
    for call in calls:
        seq = call.get("seq") if isinstance(call, dict) else None
        if not protocol.uint(seq) or seq <= previous:
            raise TraceError("Expected increasing positive model-call receipt sequences")
        previous = seq
        diagnostics = call.get("diagnostics")
        if diagnostics is None:
            diagnostics = {}
        if not isinstance(diagnostics, dict):
            raise TraceError("Invalid model-call diagnostics")
        result[seq] = {}
        for field in PHASES_BY_ID:
            value = diagnostics.get(field)
            if value is not None and (not isinstance(value, str) or not TRACE_ID.fullmatch(value)):
                raise TraceError(f"Invalid {field} in model-call diagnostics")
            result[seq][field] = value
    return result


def frozen_session_id(value):
    if isinstance(value, str) and len(value) == 36:
        try:
            session_id = UUID(value)
        except ValueError:
            return False
        return session_id.version == 4 and str(session_id) == value
    return False


def frozen_request_identity(row):
    if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or not protocol.ID.fullmatch(row["id"])
            or not protocol.is_digest(row.get("requestSha256"))):
        raise TraceError("Invalid frozen case identity")
    return {"id": row["id"], "requestSha256": row["requestSha256"]}


def frozen_trace_id(container, field):
    if not isinstance(container, dict) or field not in container:
        raise TraceError(f"Missing frozen {field}")
    value = container[field]
    if value is not None and (not isinstance(value, str) or not TRACE_ID.fullmatch(value)):
        raise TraceError(f"Invalid frozen {field}")
    return value


def frozen_session(report):
    """Project terminal Android identity, coverage and the native phase markers."""
    device = report.get("device")
    revision = device.get("revision") if isinstance(device, dict) else None
    if (report.get("executionPlatform") != "android" or not isinstance(device, dict)
            or device.get("applicationId") not in protocol.DIAGNOSTIC_APPLICATIONS or not protocol.is_digest(device.get("apkSha256"))
            or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision)
            or not protocol.uint(device.get("androidSdk"), 32) or device["androidSdk"] < 33):
        raise TraceError("Expected a frozen export from the Android diagnostic APK")
    run_id, state = report.get("runId"), report.get("state")
    if not frozen_session_id(run_id) or state not in ("succeeded", "failed", "cancelled", "interrupted"):
        raise TraceError("Expected a terminal frozen session with a valid run ID")
    pins = {key: report.get(key) for key in ("packSha256", "casePackSha256", "sourceSha256", "modelSha256")}
    engine, runtime = report.get("engine"), report.get("runtime")
    if (not all(protocol.is_digest(pins[key]) for key in ("packSha256", "sourceSha256", "modelSha256"))
            or not isinstance(engine, str) or engine not in FROZEN_RUNTIMES or FROZEN_RUNTIMES[engine] != runtime):
        raise TraceError("Invalid frozen session provenance")
    dispatches, planned, completed, rows = (
        report.get(key) for key in ("toolDispatches", "planned", "completed", "cases")
    )
    if (not protocol.uint(dispatches) or dispatches != 0 or not protocol.uint(planned) or not protocol.uint(completed)
            or not 1 <= planned <= 16 or not isinstance(rows, list) or not len(rows) == completed <= planned
            or (state == "succeeded" and completed != planned) or "pendingCase" not in report):
        raise TraceError("Invalid frozen session coverage")

    prep_id = frozen_trace_id(report.get("preparation"), "tracePreparationId")
    preparation = {"tracePreparationId": prep_id}
    owners = [({"kind": "preparation"}, preparation)]
    cases = []
    seen = set()
    used_model = False
    for row in rows:
        case = frozen_request_identity(row)
        finish, model_state, metrics = row.get("finish"), row.get("modelState"), row.get("metrics")
        unsupported = finish == "unsupported-bitnet-grammar"
        if (case["id"] in seen or finish not in FROZEN_FINISHES
                or (unsupported and (engine != "bitnet" or model_state is not None or metrics != {}))
                or (not unsupported and model_state != ("reused-model" if used_model else "fresh-model"))):
            raise TraceError("Invalid frozen case coverage")
        call_id = None if unsupported else frozen_trace_id(metrics, "traceCallId")
        case.update(finish=finish, modelState=model_state, traceCallId=call_id)
        cases.append(case)
        owners.append(({"kind": "case", "id": case["id"]}, case))
        seen.add(case["id"])
        used_model |= not unsupported

    pending = report["pendingCase"]
    if pending is not None:
        pending = frozen_request_identity(pending)
        if pending["id"] in seen or completed == planned or state == "succeeded":
            raise TraceError("Invalid pending frozen case coverage")

    try:
        if __package__:
            from .frozen_receipt import check_session_state
        else:
            from frozen_receipt import check_session_state
        check_session_state(report)
    except (protocol.EvidenceError, KeyError, ValueError, TypeError) as error:
        raise TraceError("Frozen session contradicts its native model or measurement stages") from error
    return owners, {
        "runId": run_id, "state": state, "planned": planned, "completed": completed,
        "pendingCase": pending, "unreportedCases": planned - completed - (pending is not None),
        "executionPlatform": "android", **pins, "engine": engine, "runtime": runtime,
        "device": {key: device[key] for key in ("applicationId", "apkSha256", "revision", "androidSdk")},
        "preparation": preparation, "cases": cases,
        **({"capturedSource": report["capturedSource"]} if "capturedSource" in report else {}),
    }


def run_trace_query(trace_processor, trace, query):
    # The classic query form emits CSV across supported native versions.
    try:
        return subprocess.run(
            [trace_processor.absolute(), "-Q", query, trace.absolute()],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30, check=True,
        ).stdout
    except subprocess.TimeoutExpired:
        raise TraceError("Trace Processor query timed out") from None
    except subprocess.CalledProcessError:
        raise TraceError("Trace Processor query failed. Use a local binary with the query subcommand") from None


def phase_query(trace_processor, trace, application_id):
    if application_id not in protocol.DIAGNOSTIC_APPLICATIONS:
        raise TraceError("Expected a known diagnostic application")
    # Strictly bound the output by both row length and count in the query. One
    # extra row detects an oversized result without silently losing duplicates.
    names = ", ".join(f"'{phase}'" for phase in PHASES)
    # Linux task comm can contain only the first 15 bytes. Treat that name
    # like missing identity and retain the existing marker correlation.
    truncated_name = application_id[:15]
    query = f"""
SELECT s.id AS id, s.ts AS ts, s.dur AS dur, s.name AS name
FROM slice AS s
JOIN thread_track AS t ON t.id = s.track_id
LEFT JOIN thread AS th ON th.utid = t.utid
LEFT JOIN process AS p ON p.upid = th.upid
WHERE (p.name IS NULL OR p.name IN ('{application_id}', '{truncated_name}'))
  AND substr(s.name, 1, 7) = 'trollm/'
  AND substr(s.name, 8, 32) NOT GLOB '*[^0-9a-f]*'
  AND substr(s.name, 40, 1) = '/'
  AND substr(s.name, 41) IN ({names})
  AND length(CAST(s.name AS BLOB)) = length(s.name)
ORDER BY s.id
LIMIT {MAX_ROWS + 1}
"""
    result = run_trace_query(trace_processor, trace, query)
    groups = defaultdict(list)
    try:
        reader = csv.reader(io.StringIO(result.decode("ascii")), strict=True)
        if next(reader, None) != ["id", "ts", "dur", "name"]:
            raise TraceError("Unexpected Trace Processor CSV header")
        for index, (slice_id, start, duration, name) in enumerate(reader):
            if index >= MAX_ROWS:
                raise TraceError("Trace Processor returned too many model-phase slices")
            match = PHASE_NAME.fullmatch(name.encode("ascii"))
            if match is None:
                raise TraceError("Unexpected Trace Processor slice name")
            trace_id, phase = (part.decode("ascii") for part in match.groups())
            duration = int(duration)
            groups[trace_id, phase].append({"sliceId": int(slice_id), "startNs": int(start),
                                           "durationNs": duration if duration >= 0 else None})
    except TraceError:
        raise
    except (ValueError, csv.Error):
        raise TraceError("Invalid Trace Processor CSV output") from None
    return groups


def match_phases(receipts, slices, *, owner_field="receiptSeqs"):
    owners = defaultdict(list)
    for receipt, ids in receipts:
        for field, phases in PHASES_BY_ID.items():
            trace_id = ids.get(field)
            if trace_id is not None:
                for phase in phases:
                    owners[trace_id, phase].append(receipt)
                if field == "traceCallId" and (trace_id, "call") in slices:
                    owners[trace_id, "call"].append(receipt)

    result = []
    for trace_id, phase in sorted(owners.keys() | slices.keys()):
        phase_owners = owners.get((trace_id, phase), [])
        candidates = slices.get((trace_id, phase), [])
        if not phase_owners:
            status = "unmatched"
        elif len(phase_owners) > 1 or len(candidates) > 1:
            status = "ambiguous"
        elif not candidates:
            status = "absent"
        elif candidates[0]["durationNs"] is None:
            status = "unfinished"
        else:
            status = "matched"
        result.append({"traceId": trace_id, "phase": phase, owner_field: phase_owners,
                       "status": status, "slices": candidates})
    return result


def frozen_phase_durations(trace_processor, snapshot, phases, counts):
    # An end marker closes whoever is at the top of its thread's ATrace
    # stack. Retain imported candidates when continuity is uncertain.
    matched = [phase for phase in phases if phase["status"] == "matched"]
    status = None
    if matched:
        if phase_trace_loss(counts):
            status = "trace_loss_reported"
        elif counts["compressedTracePackets"]:
            status = "unsupported_trace_format"
        else:
            query = f"SELECT EXISTS (SELECT 1 FROM stats WHERE value > 0 AND ({PHASE_CONTINUITY_LOSS_SQL})) AS loss"
            result = run_trace_query(trace_processor, snapshot, query).splitlines()
            if result == [b'"loss"', b"1"]:
                status = "trace_loss_reported"
            elif result != [b'"loss"', b"0"]:
                raise TraceError("Invalid Trace Processor phase continuity output")
    for phase in matched:
        if status:
            phase["status"] = status
    for phase in phases:
        phase["durationNs"] = phase["slices"][0]["durationNs"] if phase["status"] == "matched" else None


def scheduling_rows(trace_processor, trace, windows):
    # Slice IDs and times come from the first query on this same snapshot.
    # Select only known relevant threads and avoid joining each phase to every
    # sched row in its window. Closed sched intervals have a terminal state.
    # Restrict loss checks to transport, clock, scheduler and marker evidence.
    ids = ", ".join(str(window["sliceId"]) for window in windows)
    earliest = min(window["startNs"] for window in windows)
    latest = max(window["startNs"] + window["durationNs"] for window in windows)
    query = f"""
WITH targets AS (
  SELECT s.id, t.utid, th.upid
  FROM slice AS s
  JOIN thread_track AS t ON t.id = s.track_id
  JOIN thread AS th ON th.utid = t.utid
  WHERE s.id IN ({ids})
), relevant_threads AS (
  SELECT utid FROM targets
  UNION
  SELECT utid FROM thread WHERE upid IN (SELECT upid FROM targets)
), trace_loss AS (
  SELECT 1 FROM stats
  WHERE value > 0 AND (
    {PHASE_CONTINUITY_LOSS_SQL}
    OR name IN ('mismatched_sched_switch_tids', 'compact_sched_has_parse_errors')
  ) LIMIT 1
), intervals AS (
  SELECT sc.utid, th.upid, sc.ts, sc.ts + sc.dur AS end_ts
  FROM sched AS sc
  JOIN thread AS th ON th.utid = sc.utid
  WHERE NOT EXISTS (SELECT 1 FROM trace_loss)
    AND sc.utid IN (SELECT utid FROM relevant_threads)
    AND sc.dur > 0 AND sc.end_state IS NOT NULL
    AND sc.ts < {latest} AND sc.ts + sc.dur > {earliest}
  LIMIT {MAX_SCHED_ROWS + 1}
)
SELECT 0 AS kind, id, utid, coalesce(upid, -1) AS upid, 0 AS start_ns, 0 AS end_ns FROM targets
UNION ALL
SELECT 1, 0, utid, coalesce(upid, -1), ts, end_ts FROM intervals
UNION ALL
SELECT 2, 0, 0, 0, 0, 0 FROM trace_loss
"""
    raw = run_trace_query(trace_processor, trace, query)
    targets = {}
    intervals = defaultdict(list)
    process_ids = {}
    loss = False
    try:
        reader = csv.reader(io.StringIO(raw.decode("ascii")), strict=True)
        if next(reader, None) != ["kind", "id", "utid", "upid", "start_ns", "end_ns"]:
            raise TraceError("Unexpected Trace Processor scheduling CSV header")
        interval_count = 0
        for row in reader:
            kind, slice_id, utid, upid, start, end = map(int, row)
            if kind == 0 and slice_id not in targets and len(targets) < len(windows):
                targets[slice_id] = utid, upid
            elif kind == 1 and start < end:
                interval_count += 1
                if interval_count > MAX_SCHED_ROWS:
                    raise TraceError("Trace Processor returned too many relevant scheduler intervals")
                intervals[utid].append((start, end))
                process_ids[utid] = upid
            elif kind == 2 and not loss:
                loss = True
            else:
                raise TraceError("Unexpected Trace Processor scheduling row")
        if targets.keys() != {window["sliceId"] for window in windows}:
            raise TraceError("Trace Processor did not identify all matched phase threads")
    except TraceError:
        raise
    except (ValueError, csv.Error):
        raise TraceError("Invalid Trace Processor scheduling CSV output") from None
    return targets, intervals, process_ids, loss


class IntervalIndex:
    def __init__(self, intervals):
        self.starts = sorted(start for start, _ in intervals)
        self.ends = sorted(end for _, end in intervals)
        self.start_totals = list(accumulate(self.starts, initial=0))
        self.end_totals = list(accumulate(self.ends, initial=0))

    def running_before(self, ts):
        starts = bisect_left(self.starts, ts)
        ends = bisect_left(self.ends, ts)
        # Count time since every start, then subtract time since every end.
        return ts * (starts - ends) - self.start_totals[starts] + self.end_totals[ends]

    def overlap(self, start, end):
        count = bisect_left(self.starts, end) - bisect_right(self.ends, start)
        return self.running_before(end) - self.running_before(start), count


def scheduling_measurement(status, running=None, count=None):
    return {"status": status, "observedRunningNs": running, "overlapSliceCount": count}


def measure_scheduling(index, start, end):
    if index is not None:
        running, count = index.overlap(start, end)
        if running > 0:
            return scheduling_measurement("observed", running, count)
    return scheduling_measurement("no_closed_overlap")


def phase_scheduling(trace_processor, trace, phases, counts):
    matched = [phase for phase in phases if phase["status"] == "matched"]
    windows = [phase["slices"][0] for phase in matched if phase["slices"][0]["durationNs"] > 0]
    loss = phase_trace_loss(counts)
    compressed = bool(counts["compressedTracePackets"])
    targets, threads, processes = {}, {}, {}
    invalid_threads, invalid_processes = set(), set()
    if windows and not loss and not compressed:
        targets, intervals, process_ids, loss = scheduling_rows(trace_processor, trace, windows)
        marker_threads = {utid for utid, _ in targets.values()}
        process_intervals = defaultdict(list)
        for utid, spans in intervals.items():
            spans.sort()
            upid = process_ids[utid]
            # A migrating thread still cannot run simultaneously on two CPUs.
            if any(start < prev_end for (_, prev_end), (start, _) in zip(spans, spans[1:])):
                invalid_threads.add(utid)
                invalid_processes.add(upid)
                continue
            if utid in marker_threads:
                threads[utid] = IntervalIndex(spans)
            if upid >= 0:
                process_intervals[upid].extend(spans)
        processes = {upid: IntervalIndex(spans) for upid, spans in process_intervals.items()
                     if upid not in invalid_processes}

    for phase in matched:
        window = phase["slices"][0]
        if compressed:
            marker = process = scheduling_measurement("unsupported_trace_format")
        elif window["durationNs"] == 0:
            marker = process = scheduling_measurement("empty_window")
        elif loss:
            marker = process = scheduling_measurement("trace_loss_reported")
        else:
            utid, upid = targets[window["sliceId"]]
            start = window["startNs"]
            end = start + window["durationNs"]
            marker = (scheduling_measurement("inconsistent_intervals") if utid in invalid_threads
                      else measure_scheduling(threads.get(utid), start, end))
            if upid < 0:
                process = scheduling_measurement("process_unavailable")
            elif upid in invalid_processes:
                process = scheduling_measurement("inconsistent_intervals")
            else:
                process = measure_scheduling(processes.get(upid), start, end)
        phase["cpuScheduling"] = {"markerThread": marker, "knownProcessThreads": process}


def rail_fields(data, fields):
    """Read selected protobuf fields, rejecting ambiguous wire encodings."""
    values = {}
    for number, wire, value in proto_fields(data):
        if number in fields:
            if fields[number] != wire or number in values:
                return None
            values[number] = value
    return values


def legacy_rail_header(config, trace_uuid):
    if config is None or trace_uuid is None:
        return False
    uuid = rail_fields(trace_uuid, {1: 0, 2: 0})  # TraceUuid.msb and .lsb.
    config_uuid = rail_fields(config, {27: 0, 28: 0})
    if uuid is None or uuid.keys() != {1, 2} or not any(uuid.values()) or config_uuid is None:
        return False
    if config_uuid and (config_uuid.get(27, 0), config_uuid.get(28, 0)) != (uuid[1], uuid[2]):
        return False
    power_sources = []
    for source in messages(config, 2):  # TraceConfig.data_sources
        fields = rail_fields(source, {1: 2})  # TraceConfig.DataSource.config
        if fields is None or 1 not in fields:
            return False
        source_config = rail_fields(fields[1], {1: 2, 106: 2})  # Name and android_power_config.
        if source_config is None or 1 not in source_config:
            return False
        if source_config[1] == POWER:
            power = rail_fields(source_config.get(106, b""), {3: 0})
            power_sources.append(power is not None and power.get(3) == 1)  # collect_power_rails
    return power_sources == [True]


def raw_rail_samples(trace):
    # Native power_rails tracks are interned by descriptor name and session UUID,
    # whereas HAL samples identify a rail by index. Verify that these keys can
    # be joined one-to-one before trusting any imported counter rows.
    # The caller supplies one original capture. Legacy packets can omit the
    # provenance needed to identify a splice with no surviving boundary marks.
    descriptors, indices = {}, {}
    samples = defaultdict(list)
    trace_uuid = trace_config = None
    uuid_count = 0
    seen_sequences = set()
    sequences_with_defaults = set()
    rail_stream = None
    replay_pending = False
    legacy_header = False
    legacy_envelopes_valid = True
    legacy_clock_valid = True
    single_legacy_descriptor_block = True
    legacy_epochs = []
    epoch_start = epoch_end = None
    previous_epoch_end = None
    epoch_packet_start = last_rail_packet = 0
    reset_time = None
    loss = False
    sample_count = 0
    packet_fields = {6: 2, 8: 0, 10: 0, 13: 0, 33: 2, 40: 2, 41: 0, 42: 0, 50: 2,
                     58: 0, 59: 2, 87: 0, 89: 2, 98: 0, 133: 2}
    legacy_payload_fields = {6, 33, 40, 89}
    legacy_packet_metadata = {3: 0, 8: 0, 10: 0, 13: 0, 41: 0, 42: 0, 58: 0,
                              59: 2, 79: 0, 87: 0, 98: 0}
    for packet in messages(memoryview(trace), 1):
        fields = rail_fields(packet, packet_fields)
        if fields is None:
            return "unsupported_rail_identity", {}, (), loss
        if any(field in fields for field in COMPRESSED_PACKET_FIELDS):
            return "unsupported_trace_format", {}, (), loss
        if fields.get(98):  # A producer on a remote machine.
            return "unsupported_rail_identity", {}, (), loss
        legacy_payloads = legacy_payload_fields.intersection(fields)
        if legacy_payloads:
            # TracePacket.data is a oneof. Another payload can prevent
            # Trace Processor from retaining the raw field used as evidence.
            legacy_envelopes_valid &= len(legacy_payloads) == 1 and all(
                number in legacy_payloads or legacy_packet_metadata.get(number) == wire
                for number, wire, _ in proto_fields(packet)
            )
        sequence = fields.get(10, 0)
        flags = fields.get(13, 0)
        # Perfetto also sets the legacy loss bit on the first packet of a
        # sequence. Later reports or an explicit reason indicate loss.
        dropped = fields.get(42, 0)
        loss |= dropped > 1 or bool(dropped and (not sequence or sequence in seen_sequences))
        if max(sequence, flags, dropped) >= 1 << 32:
            return "unsupported_rail_identity", {}, (), loss
        if sequence and sequence in seen_sequences and fields.get(87):
            return "unsupported_rail_identity", {}, (), loss
        if sequence:
            seen_sequences.add(sequence)
            if len(seen_sequences) > MAX_TRACE_SEQUENCES:
                return "unsupported_rail_identity", {}, (), loss
            if 59 in fields:  # TracePacketDefaults may override the packet clock.
                sequences_with_defaults.add(sequence)
        if 33 in fields:  # TracePacket.trace_config, if present.
            if trace_config is not None:
                return "unsupported_rail_identity", {}, (), loss
            trace_config = fields[33]
        if 89 in fields:  # TracePacket.trace_uuid, if present.
            if trace_uuid is not None and trace_uuid != fields[89]:
                return "unsupported_rail_identity", {}, (), loss
            trace_uuid = fields[89]
            uuid_count += 1
        if 6 in fields:  # TracePacket.clock_snapshot
            # Native metadata can retain only the first explicit primary clock.
            primary = rail_fields(fields[6], {2: 0})  # ClockSnapshot.primary_trace_clock
            legacy_clock_valid &= primary is not None and primary.get(2, BOOTTIME_CLOCK_ID) == BOOTTIME_CLOCK_ID
            for raw_clock in messages(fields[6], 1):
                clock = rail_fields(raw_clock, {1: 0, 3: 0, 4: 0})
                # Trace Processor reads the ID as uint32. Reject aliases
                # before checking which entry describes BOOTTIME.
                if clock is None or not 0 < clock.get(1, 0) < 1 << 32:
                    legacy_clock_valid = False
                elif clock[1] == BOOTTIME_CLOCK_ID:
                    legacy_clock_valid &= not clock.get(3, 0) and clock.get(4, 1) == 1
        # Recognize both encodings. A reset can precede the descriptor replay
        # in a separate packet and may lack a timestamp.
        old_clear = fields.get(41, 0)  # TracePacket.incremental_state_cleared
        if old_clear not in (0, 1):
            return "unsupported_rail_identity", {}, (), loss
        cleared = old_clear or flags & 1  # SEQ_INCREMENTAL_STATE_CLEARED
        loss |= bool(cleared and not sequence)
        packet_time = fields.get(8)
        boot_clock = fields.get(58, BOOTTIME_CLOCK_ID) == BOOTTIME_CLOCK_ID
        if rail_stream is not None and sequence == rail_stream[0] and cleared:
            if not rail_stream[1] and replay_pending:
                return "unsupported_rail_identity", {}, (), loss
            if not rail_stream[1]:
                reset_time = packet_time
                legacy_clock_valid &= reset_time is None or boot_clock and reset_time >= last_rail_packet
            replay_pending = True
        if 40 not in fields:
            continue
        power = fields[40]
        session = None
        for number, wire, value in proto_fields(power):
            if number in (1, 2) and wire != 2:  # descriptors and energy_data
                return "unsupported_rail_identity", {}, (), loss
            if number == 3:  # session_uuid
                if wire != 0 or session is not None:
                    return "unsupported_rail_identity", {}, (), loss
                session = value
        session = session or 0
        stream = (sequence, session)
        initial_packet = rail_stream is None
        if rail_stream is not None and rail_stream != stream:
            return "unsupported_rail_identity", {}, (), loss
        if initial_packet:
            # For a legacy replay, require recording metadata ahead of any
            # rail packets. It does not establish continuity after a reset.
            legacy_header = (not session and 33 not in fields and 89 not in fields
                             and uuid_count == 1 and legacy_rail_header(trace_config, trace_uuid))
        rail_stream = stream
        new_legacy_epoch = not session and replay_pending
        if not session:
            packet_time = packet_time or 0
            legacy_clock_valid &= boot_clock and 0 < packet_time < 1 << 63 and packet_time >= last_rail_packet
        if new_legacy_epoch:
            if not (sequence and legacy_header and single_legacy_descriptor_block
                    and epoch_start is not None):
                return "unsupported_rail_identity", {}, (), loss
            # A retained reading may carry a cached HAL timestamp. Bound the
            # eligible phase range by both measured times and writer packets.
            legacy_epochs.append((max(epoch_start, epoch_packet_start), min(epoch_end, last_rail_packet)))
            previous_epoch_end = epoch_end
            epoch_start = epoch_end = None
            legacy_clock_valid &= reset_time is None or reset_time <= packet_time
        if not session:
            if initial_packet or new_legacy_epoch:
                epoch_packet_start = packet_time
            last_rail_packet = packet_time
        can_replay = replay_pending and sequence != 0 and (session != 0 or new_legacy_epoch)
        replay_pending = False
        descriptor_indices = set()
        for descriptor in messages(power, 1):
            identity = rail_fields(descriptor, {1: 0, 2: 2})
            if identity is None or identity.keys() != {1, 2}:
                return "unsupported_rail_identity", {}, (), loss
            index, name = identity[1], identity[2]
            if index >= MAX_RAIL_TRACKS or not 0 < len(name) <= MAX_RAIL_NAME_BYTES:
                return "unsupported_rail_identity", {}, (), loss
            name = bytes(name)
            if new_legacy_epoch and index in descriptor_indices:
                return "unsupported_rail_identity", {}, (), loss
            if not session and not new_legacy_epoch and (not initial_packet or index in descriptor_indices):
                single_legacy_descriptor_block = False
            descriptor_indices.add(index)
            # An unexplained new descriptor block can mark a spliced trace.
            # Permit only exact replays on an explicitly reset known stream.
            if sample_count and (not can_replay or index not in descriptors):
                return "unsupported_rail_identity", {}, (), loss
            if (indices.setdefault(name, index) != index
                    or descriptors.setdefault(index, (name, descriptor)) != (name, descriptor)):
                return "unsupported_rail_identity", {}, (), loss
            samples[name]  # Keep descriptor-only tracks for the import check.
        if new_legacy_epoch and descriptor_indices != descriptors.keys():
            return "unsupported_rail_identity", {}, (), loss
        for sample in messages(power, 2):
            values = rail_fields(sample, {1: 0, 2: 0, 3: 0})
            if values is None or 2 not in values or values[2] >= (1 << 63) // NS_PER_MS:
                return "invalid_rail_samples", {}, (), loss
            if values.get(1) not in descriptors:
                return "unsupported_rail_identity", {}, (), loss
            name, _ = descriptors[values[1]]
            timestamp = values[2] * NS_PER_MS
            if previous_epoch_end is not None and timestamp <= previous_epoch_end:
                return "unsupported_rail_identity", {}, (), loss
            if not session:
                epoch_start = timestamp if epoch_start is None else min(epoch_start, timestamp)
                epoch_end = timestamp if epoch_end is None else max(epoch_end, timestamp)
            samples[name].append((timestamp, values.get(3)))
            sample_count += 1
            if sample_count > MAX_RAIL_SAMPLES:
                raise TraceError("Trace contained too many power rail samples")
    if rail_stream and not rail_stream[1] and replay_pending:
        return "unsupported_rail_identity", {}, (), loss
    if legacy_epochs:
        if epoch_start is None or uuid_count != 1 or not legacy_envelopes_valid:
            return "unsupported_rail_identity", {}, (), loss
        if not legacy_clock_valid or rail_stream[0] in sequences_with_defaults:
            return "invalid_rail_samples", {}, (), loss
        legacy_epochs.append((max(epoch_start, epoch_packet_start), min(epoch_end, last_rail_packet)))
    return None, samples, legacy_epochs, loss


def imported_rail_samples(trace_processor, trace):
    # Return typed rail tracks only. Bound descriptor bytes in the private
    # CSV used to identify each trace-local track, and return integer columns
    # for counter values. Neither names nor cumulative values enter the report.
    query = f"""
WITH tracks AS (
  SELECT id, CAST(extract_arg(source_arg_set_id, 'raw_name') AS BLOB) AS raw_name
  FROM counter_track WHERE type = 'power_rails'
  LIMIT {MAX_RAIL_TRACKS + 1}
), samples AS (
  SELECT c.track_id, c.ts, CASE
    WHEN c.value BETWEEN 0 AND {MAX_EXACT_COUNTER} AND c.value = CAST(c.value AS INT)
    THEN CAST(c.value AS INT) ELSE -1 END AS energy
  FROM counter AS c JOIN tracks AS t ON t.id = c.track_id
  LIMIT {MAX_RAIL_SAMPLES + 1}
), trace_loss AS (
  SELECT 1 FROM stats WHERE value > 0 AND (
    {PHASE_CONTINUITY_LOSS_SQL}
    OR name IN ('ftrace_parse_errors', 'invalid_clock_snapshots')
  ) LIMIT 1
)
SELECT 0 AS kind, id AS track_id, 0 AS ts, 0 AS energy,
       hex(substr(raw_name, 1, {MAX_RAIL_NAME_BYTES + 1})) AS name
FROM tracks
UNION ALL
SELECT 1, track_id, ts, energy, '' FROM samples
UNION ALL
SELECT 2, 0, 0, 0, '' FROM trace_loss
UNION ALL
SELECT 3, 0, 0, 0, '' WHERE (SELECT count(*) FROM machine) > 1
UNION ALL
SELECT 4, 0, 0, COALESCE(int_value, -1), ''
FROM metadata WHERE name = 'trace_time_clock_id'
"""
    raw = run_trace_query(trace_processor, trace, query)
    names, samples = {}, defaultdict(list)
    clocks = []
    loss = remote = False
    try:
        reader = csv.reader(io.StringIO(raw.decode("ascii")), strict=True)
        if next(reader, None) != ["kind", "track_id", "ts", "energy", "name"]:
            raise TraceError("Unexpected Trace Processor power rail CSV header")
        sample_count = 0
        for kind, track_id, ts, energy, name in reader:
            track_id, ts, energy = int(track_id), int(ts), int(energy)
            if kind == "0" and track_id not in names and track_id >= 0:
                if len(names) == MAX_RAIL_TRACKS:
                    raise TraceError("Trace Processor returned too many power rail tracks")
                names[track_id] = bytes.fromhex(name)
            elif kind == "1" and track_id in names:
                sample_count += 1
                if sample_count > MAX_RAIL_SAMPLES:
                    raise TraceError("Trace Processor returned too many power rail samples")
                samples[track_id].append((ts, energy))
            elif kind == "2":
                loss = True
            elif kind == "3":
                remote = True
            elif kind == "4":
                clocks.append(energy)
            else:
                raise TraceError("Unexpected Trace Processor power rail row")
    except TraceError:
        raise
    except (ValueError, csv.Error):
        raise TraceError("Invalid Trace Processor power rail CSV output") from None
    return names, samples, loss, remote, clocks


def verify_rail_tracks(names, imported, raw):
    if len(names) != len(raw) or set(names.values()) != raw.keys():
        return "unsupported_rail_identity", {}
    tracks = {}
    for track_id, name in names.items():
        readings = raw[name]
        # Confirm both import coverage and the usual boot-time trace clock.
        # Perfetto fills absent energies with zero and stores uint64 as a
        # double. Only raw values can distinguish these from exact readings.
        expected = []
        for ts, energy in readings:
            imported_value = 0 if energy is None else energy
            if imported_value > MAX_EXACT_COUNTER:
                imported_value = -1
            expected.append((ts, imported_value))
        if sorted(expected) != sorted(imported[track_id]):
            return "invalid_rail_samples", {}
        if readings:
            readings.sort(key=lambda reading: reading[0])
            tracks[track_id] = ([ts for ts, _ in readings], readings)
    return None, tracks


def rail_measurement(track_id, readings, loss, outside_legacy_epoch):
    first, first_energy = readings[0]
    last, last_energy = readings[-1]
    energy_delta = None
    if loss:
        status = "trace_loss_reported"
    elif outside_legacy_epoch:
        status = "outside_rail_epoch"
    elif any(energy is None for _, energy in readings):
        status = "missing_energy"
    elif any(energy > MAX_EXACT_COUNTER for _, energy in readings):
        status = "unsafe_precision"
    else:
        if any(ts == prev_ts and energy != prev_energy
               for (prev_ts, prev_energy), (ts, energy) in pairwise(readings)):
            status = "conflicting_samples"
        elif first == last:
            status = "single_sample_time"
        elif any(energy < prev_energy for (_, prev_energy), (_, energy) in pairwise(readings)):
            status = "counter_reset"
        else:
            status = "observed"
            energy_delta = last_energy - first_energy
    return {"trackId": track_id, "status": status, "sampleCount": len(readings),
            "firstSampleNs": first, "lastSampleNs": last,
            "coveredNs": last - first if last > first and not outside_legacy_epoch else None,
            "energyDeltaUj": energy_delta}


def phase_rail_energy(trace_processor, snapshot, trace, phases, counts):
    matched = [phase for phase in phases if phase["status"] == "matched"]
    if not matched:
        return
    status, raw, legacy_epochs, loss = raw_rail_samples(trace)
    loss |= phase_trace_loss(counts)
    tracks = {}
    if status is None and raw:
        names, samples, import_loss, remote, clocks = imported_rail_samples(trace_processor, snapshot)
        loss |= import_loss
        if remote:
            status = "unsupported_rail_identity"
        elif (legacy_epochs or clocks) and clocks != [BOOTTIME_CLOCK_ID]:
            # Native rail counters can use the raw HAL timestamp even when
            # imported slices use a different trace clock.
            status = "invalid_rail_samples"
        else:
            status, tracks = verify_rail_tracks(names, samples, raw)

    row_budget = MAX_RAIL_REPORT_ROWS
    sample_budget = MAX_RAIL_WINDOW_SAMPLES
    ordered_tracks = sorted(tracks.items())
    epoch_starts = [start for start, _ in legacy_epochs]
    for phase in matched:
        window = phase["slices"][0]
        start = window["startNs"]
        end = start + window["durationNs"]
        epoch = bisect_right(epoch_starts, start) - 1
        outside_legacy_epoch = bool(legacy_epochs) and (epoch < 0 or end > legacy_epochs[epoch][1])
        rails = []
        for track_id, (times, readings) in ordered_tracks:
            # Samples are points. A measurement at either boundary is in-window.
            left = bisect_left(times, start)
            right = bisect_right(times, end)
            if left == right:
                continue
            row_budget -= 1
            sample_budget -= right - left
            if row_budget < 0 or sample_budget < 0:
                raise TraceError("Matched phases exceeded the power rail analysis limit")
            rails.append(rail_measurement(track_id, readings[left:right], loss, outside_legacy_epoch))
        if status:
            phase_status = status
        elif loss:
            phase_status = "trace_loss_reported"
        elif outside_legacy_epoch:
            phase_status = "outside_rail_epoch"
        elif any(rail["status"] == "observed" for rail in rails):
            phase_status = "observed"
        else:
            phase_status = "no_usable_delta" if rails else "no_rail_samples"
        phase["railEnergy"] = {"status": phase_status, "rails": rails}


def analyze(args):
    receipt_data = read_local(args.checkpoint, 32 * MIB)
    document = diagnostic_document(receipt_data)
    frozen = document.get("format") == FROZEN_RESULTS
    application_id = diagnostic_application(document)
    if frozen:
        if getattr(args, "metrics_output", None) is not None:
            raise TraceError("--metrics-output requires an Android workflow checkpoint with receipt sequences")
        if len(receipt_data) > 4 * MIB:
            raise TraceError("Frozen export exceeded the byte limit")
        owners, session = frozen_session(document)
        scope, digest_field = FROZEN_SCOPE, "frozenResultsSha256"
        projected = {"session": session}
    else:
        receipts = checkpoint_receipts(document)
        owners = receipts.items()
        scope, digest_field = "diagnostic_model_receipts_and_local_trace", "checkpointSha256"
        projected = {"modelCalls": [{"seq": seq, **ids} for seq, ids in receipts.items()]}
    trace = read_local(args.trace, 16 * MIB)
    counts = trace_counts(trace, model_phases=True)
    cpu_scheduling = getattr(args, "cpu_scheduling", False)
    rail_energy = getattr(args, "rail_energy", False)
    if (frozen or cpu_scheduling or rail_energy) and not counts["compressedTracePackets"]:
        counts["ftraceStatsLossObserved"] = ftrace_stats_loss(trace)
    # Trace Processor takes a filename. Use the same bounded bytes for its
    # input, the loss counters, and the hash even if the original path changes.
    with tempfile.NamedTemporaryFile(prefix=".trollm-perfetto-analysis-", suffix=".pftrace") as snapshot:
        snapshot.write(trace)
        snapshot.flush()
        snapshot_path = Path(snapshot.name)
        phases = match_phases(owners, phase_query(args.trace_processor, snapshot_path, application_id),
                              owner_field="owners" if frozen else "receiptSeqs")
        if frozen:
            frozen_phase_durations(args.trace_processor, snapshot_path, phases, counts)
        if cpu_scheduling:
            phase_scheduling(args.trace_processor, snapshot_path, phases, counts)
        if rail_energy:
            phase_rail_energy(args.trace_processor, snapshot_path, trace, phases, counts)
    return {
        "scope": scope,
        "applicationId": application_id,
        "traceSha256": hashlib.sha256(trace).hexdigest(),
        digest_field: hashlib.sha256(receipt_data).hexdigest(),
        "ftraceBundlesReportingLoss": counts["ftraceBundlesReportingLoss"],
        "atraceWarningsPresent": bool(counts["atraceWarnings"]),
        "bufferChunksDiscarded": counts.get("bufferChunksDiscarded"),
        **projected,
        "phases": phases,
    }


def analyze_for_cli(args):
    result = analyze(args)
    if args.metrics_output is not None:
        try:
            envelope = phase_metrics.build(
                result, receipt_seq=args.receipt_seq, phase=args.phase,
                cpu_scheduling=args.cpu_scheduling, rail_energy=args.rail_energy,
            )
            raw = protocol.canonical(envelope) + b"\n"
            protocol.require(len(raw) <= phase_metrics.MAX_BYTES,
                             "Phase metrics exceeded the byte limit." + phase_metrics.SPLIT)
            protocol.write_new_private(args.metrics_output, raw)
        except protocol.EvidenceError as error:
            raise TraceError(str(error)) from None
    return result


def main():
    if sys.argv[1:2] == ["analyze"]:
        parser = argparse.ArgumentParser(prog=f"{Path(sys.argv[0]).name} analyze",
                                         description="Match local trace slices to Android diagnostic IDs")
        parser.add_argument("--trace", type=Path, required=True, help="Local captured .pftrace file")
        parser.add_argument("--checkpoint", type=Path, required=True,
                            help="Local Android workflow diagnostic or terminal frozen-call export")
        parser.add_argument("--trace-processor", type=Path, required=True,
                            help="Path to a local Perfetto trace_processor_shell binary")
        parser.add_argument("--cpu-scheduling", action="store_true",
                            help="Summarize observed CPU scheduling for uniquely matched complete phases")
        parser.add_argument("--rail-energy", action="store_true",
                            help="Summarize whole-device rails from a --model-phases --power capture")
        parser.add_argument("--metrics-output", type=Path,
                            help="New private file for the numeric-only phase measurements")
        parser.add_argument("--receipt-seq", type=int, help="Export phases for this checkpoint receipt only")
        parser.add_argument("--phase", choices=PHASES, help="Export this phase name only")
        args = parser.parse_args(sys.argv[2:])
        if args.metrics_output is None and (args.receipt_seq is not None or args.phase is not None):
            parser.error("--receipt-seq and --phase require --metrics-output")
        if args.metrics_output is not None and not (args.cpu_scheduling or args.rail_energy):
            parser.error("--metrics-output requires --cpu-scheduling or --rail-energy")
        if args.receipt_seq is not None and not (protocol.uint(args.receipt_seq) and args.receipt_seq > 0):
            parser.error("--receipt-seq must be a positive unsigned 64-bit integer")
        run(parser, analyze_for_cli, args)
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.epilog = "Use the analyze subcommand to match captured phases to a diagnostic export."
    parser.add_argument("--adb", default="adb", help="ADB executable")
    parser.add_argument("--serial", required=True, help="Explicit ADB device serial")
    parser.add_argument("--duration", type=int, required=True, choices=range(1, 31), metavar="1–30",
                        help="Requested trace duration in seconds")
    parser.add_argument("--max-mib", type=int, required=True, choices=range(1, 17), metavar="1–16",
                        help="Maximum trace size in MiB")
    parser.add_argument("--whole-device", action="store_true", required=True,
                        help="Acknowledge that the lab trace can contain other processes’ names and IDs")
    parser.add_argument("--power", action="store_true",
                        help="Request whole-device battery and power rails if android.power is advertised")
    parser.add_argument("--model-phases", action="store_true",
                        help="Request diagnostic app ATrace and device frequency, temperature and memory context")
    parser.add_argument("--application-id", choices=protocol.DIAGNOSTIC_APPLICATIONS,
                        help=f"App selected by --model-phases (default: {protocol.RC_DIAGNOSTIC_APPLICATION})")
    parser.add_argument("--output", type=Path, required=True, help="New trace file in an existing directory")
    args = parser.parse_args()
    if not args.serial.strip():
        parser.error("an explicit nonempty serial is required")
    run(parser, capture, args)


def run(parser, action, args):
    try:
        print(json.dumps(action(args), indent=2))
    except TraceError as error:
        parser.exit(1, f"error: {error}\n")
    except FileExistsError:
        parser.exit(1, "error: the output file already exists\n")
    except OSError as error:
        parser.exit(1, f"error: {error.strerror}\n")


if __name__ == "__main__":
    main()
