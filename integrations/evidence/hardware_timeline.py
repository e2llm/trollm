#!/usr/bin/env python3
"""Convert one Android or Linux worker's timeline to local Perfetto and CSV files."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import csv
from heapq import heappop, heappush
import io
from itertools import pairwise
import json
import math
import os
from pathlib import Path
import re
import sys
from uuid import UUID

if __package__:
    from .android_perfetto import BOOTTIME_CLOCK_ID, TraceError, read_local
    from .perfetto_track_events import Trace
else:
    from android_perfetto import BOOTTIME_CLOCK_ID, TraceError, read_local
    from perfetto_track_events import Trace


FORMAT = "trollm.hardware-timeline.v1"
TRACE_FORMAT = "trollm.hardware-timeline.v2"
FILE_BYTES = 6 * 1024 * 1024
TRACE_BYTES = 96 * 1024 * 1024
RECORD_BYTES = 4096
KINDS = {"node", "tool", "model", "verify", "load"}
TRACE_KINDS = KINDS | {"phase", "instant"}
METRICS = {
    "battery_temperature", "battery_voltage", "battery_current", "battery_charge", "battery_energy",
    "battery_charging", "battery_plugged", "thermal_status", "thermal_headroom", "process_pss",
    "process_peak_rss", "process_cpu_time", "memory_available",
    "linux_process_rss", "linux_process_peak_rss", "linux_memory_available",
}
CHANNEL = r"[A-Za-z0-9][A-Za-z0-9_. ()-]{0,95}"
OBSERVATION_COLUMNS = (
    "runId", "workerId", "timestampNs", "readStartedNs", "pollStartedNs", "sensorTimestampNs",
    "metric", "source", "unit", "value",
)
INTERVAL_COLUMNS = (
    "runId", "workerId", "intervalId", "kind", "epoch", "frames", "attempt", "ordinal", "plan",
    "node", "task", "slot", "tool", "startNs", "endNs", "durationNs", "status", "precedingJournalSeq",
    "endJournalSeq", "returned", "finish", "verifiedWeightSha256", "traceCallId", "tracePreparationId",
    "tokensIn", "tokensOut", "observations",
)
TRACE_COLUMNS = (
    "spanId", "parentId", "track", "label", "itemIndex", "retry", "origin", "modelOrdinal",
    "journalSeq", "outcome", "route", "target", "bytes", "value",
)
IDENTITY_FIELDS = (
    "kind", "epoch", "frames", "attempt", "ordinal", "slot", "plan", "node", "task", "tool",
    "parentId", "track", "label", "itemIndex", "retry", "origin", "modelOrdinal",
)


def integer(value):
    if type(value) is not int or not 0 <= value < (1 << 63):
        raise ValueError()
    return value


def label(value):
    if not isinstance(value, str) or not value or not value.isprintable():
        raise ValueError()
    return value


def matching(value, pattern):
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError()
    return value


def uuid(value):
    return str(UUID(label(value)))


def boundary(row, version=FORMAT):
    modern = version == TRACE_FORMAT
    kind = row["kind"]
    if kind not in (TRACE_KINDS if modern else KINDS):
        raise ValueError()
    edge = matching(row["edge"], "instant" if kind == "instant" else "start|end")
    parsed = {"kind": kind, "timestampNs": integer(row["timestampNs"])}
    if kind in {"node", "tool", "model"}:
        if any(field not in row for field in ("epoch", "frames", "attempt", "node", "plan")):
            raise ValueError()
    if "epoch" in row:
        parsed["epoch"] = uuid(row["epoch"])
    if "frames" in row:
        if not isinstance(row["frames"], list) or not row["frames"]:
            raise ValueError()
        parsed["frames"] = "/".join(str(integer(frame)) for frame in row["frames"])
    if kind in {"tool", "model"} and "ordinal" not in row:
        raise ValueError()
    if kind in {"model", "verify", "load"} and "slot" not in row:
        raise ValueError()
    for field in ("plan", "node", "task", "slot", "tool"):
        if field in row:
            parsed[field] = matching(row[field], r"[A-Za-z0-9_.-]{1,128}") if modern else label(row[field])
    for field in ("attempt", "ordinal", "journalSeq", "tokensIn", "tokensOut"):
        if field in row:
            parsed[field] = integer(row[field])
    for field, length in (("verifiedWeightSha256", 64), ("traceCallId", 32), ("tracePreparationId", 32)):
        if field in row:
            parsed[field] = matching(row[field], r"[0-9a-f]{%d}" % length)
    if "finish" in row:
        parsed["finish"] = matching(row["finish"], "stop|length|grammar_reject|timeout|error")
    if "returned" in row:
        if type(row["returned"]) is not bool:
            raise ValueError()
        parsed["returned"] = row["returned"]
    if modern:
        if kind in {"phase", "instant"}:
            parsed["track"] = matching(row["track"], r"[A-Za-z0-9_.-]{1,128}")
            parsed["label"] = matching(row["label"], r"[A-Za-z0-9_. -]{1,128}")
        for field in ("parentId", "itemIndex", "retry", "modelOrdinal", "bytes", "value"):
            if field in row:
                parsed[field] = integer(row[field])
        for field in ("origin", "outcome", "route", "target"):
            if field in row:
                parsed[field] = matching(row[field], r"[A-Za-z0-9_. -]{1,128}")
        if edge != "instant":
            parsed["spanId"] = integer(row["spanId"])
        key = parsed.get("spanId")
    else:
        key = tuple(parsed.get(field) for field in ("kind", "epoch", "frames", "attempt", "ordinal", "slot"))
    return key, edge, parsed


def poll(row):
    started = integer(row["startedNs"])
    readings = row["readings"]
    if not isinstance(readings, list) or len(readings) > len(METRICS):
        raise ValueError()
    observed = []
    for reading in readings:
        timestamp = integer(reading["observedAtNs"])
        read_started = integer(reading["readStartedNs"])
        if not started <= read_started <= timestamp:
            raise ValueError()
        metric = label(reading["metric"])
        value = reading["value"]
        if metric not in METRICS or type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError()
        observed.append({
            "timestampNs": timestamp, "readStartedNs": read_started, "pollStartedNs": started,
            "sensorTimestampNs": integer(reading["sensorTimestampNs"]) if "sensorTimestampNs" in reading else None,
            "metric": metric, "unit": matching(reading["unit"], CHANNEL),
            "source": matching(reading["source"], CHANNEL), "value": value,
        })
    if len({row["metric"] for row in observed}) != len(observed):
        raise ValueError()
    return started, observed


def clock_sample(row):
    result = {field: integer(row[field]) for field in ("clockSampleNs", "wallTimeMs", "clockUncertaintyNs")}
    if result["wallTimeMs"] >= (1 << 63) // 1_000_000:
        raise ValueError()
    return result


def parse_header(row, size):
    version = row["format"]
    if version not in (FORMAT, TRACE_FORMAT) or row["clock"] != "boottime_ns":
        raise ValueError()
    header = {
        "format": version, "clock": "boottime_ns",
        "runId": uuid(row["runId"]), "workerId": uuid(row["workerId"]),
        **{name: integer(row[name]) for name in (
            "resolutionNs", "captureStartedNs", "nominalPollNs", "headroomPollNs",
            "pollLimit", "boundaryLimit", "byteLimit",
        )},
    }
    if not all(header[field] > 0 for field in ("resolutionNs", "nominalPollNs", "headroomPollNs")):
        raise ValueError()
    if version == TRACE_FORMAT:
        if (header["byteLimit"] > TRACE_BYTES or header["pollLimit"] > 24_000
                or header["boundaryLimit"] > 262_144 or size > header["byteLimit"]
                or type(row["resumed"]) is not bool):
            raise ValueError()
        header.update(clock_sample(row), workerIndex=integer(row["workerIndex"]), resumed=row["resumed"])
        if ("flowSha256" in row) == ("packSha256" in row):
            raise ValueError()
        identity = "flowSha256" if "flowSha256" in row else "packSha256"
        header[identity] = matching(row[identity], r"[0-9a-f]{64}")
        if "bootId" in row:
            header["bootId"] = matching(row["bootId"], r"[0-9a-f]{64}")
    elif size > FILE_BYTES:
        raise ValueError()
    return header


def interval(start, end):
    begin = start and start["timestampNs"]
    finish = end and end["timestampNs"]
    if start and end:
        if finish < begin:
            raise TraceError("Hardware timeline interval runs backwards")
        if any(start.get(field) != end.get(field) for field in IDENTITY_FIELDS):
            raise TraceError("Hardware timeline interval identity changed")
    row = (start or end).copy()
    row.pop("timestampNs")
    row.pop("journalSeq", None)
    if end:
        for field in ("returned", "finish", "verifiedWeightSha256", "traceCallId", "tracePreparationId",
                      "tokensIn", "tokensOut", "outcome", "route", "target", "bytes", "value"):
            if field in end:
                row[field] = end[field]
    row.update(startNs=begin, endNs=finish,
               status="complete" if start and end else ("missing_end" if start else "missing_start"),
               precedingJournalSeq=start and start.get("journalSeq"),
               endJournalSeq=end and end.get("journalSeq"))
    return row


def load(raw):
    if len(raw) > TRACE_BYTES:
        raise TraceError("Timeline exceeds the worker byte limit")
    header = footer = None
    polls, readings, intervals, gaps = [], [], [], []
    pending = {}
    completed = set()
    boundaries = 0
    partial_tail = False
    for number, line in enumerate(io.BytesIO(raw), 1):
        if not line.endswith(b"\n"):
            partial_tail = True
            break
        try:
            if len(line) > RECORD_BYTES or footer is not None:
                raise ValueError()
            row = json.loads(line)
            kind = row["type"]
            if number == 1 and kind == "header":
                header = parse_header(row, len(raw))
            elif header is None:
                raise ValueError()
            elif kind == "boundary":
                boundaries += 1
                if boundaries > header["boundaryLimit"]:
                    raise ValueError()
                key, edge, parsed = boundary(row, header["format"])
                if edge == "instant":
                    timestamp = parsed.pop("timestampNs")
                    parsed.update(status="instant", startNs=timestamp, endNs=timestamp)
                    intervals.append(parsed)
                elif key in completed:
                    raise ValueError()
                elif key in pending:
                    previous_edge, previous = pending.pop(key)
                    if edge == previous_edge:
                        raise ValueError()
                    intervals.append(interval(previous, parsed) if edge == "end" else interval(parsed, previous))
                    # A legacy lazy slot may retry a failed weight load with identical labels.
                    if header["format"] == TRACE_FORMAT or parsed["kind"] not in ("verify", "load"):
                        completed.add(key)
                else:
                    pending[key] = (edge, parsed)
            elif kind == "poll":
                if len(polls) >= header["pollLimit"]:
                    raise ValueError()
                started, observed = poll(row)
                polls.append(started)
                readings.extend(observed)
            elif kind == "gap" and header["format"] == TRACE_FORMAT:
                gaps.append({field: integer(row[field]) for field in ("timestampNs", "droppedPolls", "droppedBoundaries")})
            elif kind == "end":
                footer = {field: integer(row[field]) for field in ("captureEndedNs", "droppedPolls", "droppedBoundaries")}
                if header["format"] == TRACE_FORMAT:
                    footer["endClock"] = clock_sample(row)
            else:
                raise ValueError()
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            raise TraceError(f"Invalid hardware timeline record {number}") from None
    if header is None or (footer is not None and partial_tail):
        raise TraceError("Hardware timeline has an invalid header or footer")
    for edge, row in pending.values():
        intervals.append(interval(row, None) if edge == "start" else interval(None, row))
    ids = {field: header[field] for field in ("runId", "workerId")}
    for row in readings:
        row.update(ids)
    polls.sort()
    readings.sort(key=lambda row: (row["timestampNs"], row["metric"], row["source"]))
    times = [row["timestampNs"] for row in readings]
    if header["format"] == TRACE_FORMAT:
        # Span allocation order breaks ties at clock resolution.
        intervals.sort(key=lambda row: (position(row), row.get("spanId", 1 << 63)))
    else:
        intervals.sort(key=lambda row: (position(row), row["kind"], row.get("attempt", 0), row.get("ordinal", 0)))
    for index, row in enumerate(intervals, 1):
        row.update(ids, intervalId=index)
        if row["status"] == "complete":
            begin, finish = row["startNs"], row["endNs"]
            row.update(durationNs=finish - begin, observations=bisect_left(times, finish) - bisect_left(times, begin))
    seen_times = [*polls, *times, *(gap["timestampNs"] for gap in gaps)]
    seen_times.extend(row[key] for row in intervals for key in ("startNs", "endNs") if row[key] is not None)
    if seen_times and (min(seen_times) < header["captureStartedNs"]
                       or footer is not None and max(seen_times) > footer["captureEndedNs"]):
        raise TraceError("An observation falls outside the worker clock segment")
    if footer is not None and footer["captureEndedNs"] < header["captureStartedNs"]:
        raise TraceError("Hardware timeline footer precedes its header")
    incomplete = sum(row["status"].startswith("missing_") for row in intervals)
    metadata = {
        **header, **(footer or {"captureEndedNs": None, "droppedPolls": None, "droppedBoundaries": None}),
        # Retain the v1 closure indicator. Coverage also accounts for actual losses.
        "complete": footer is not None, "closed": footer is not None,
        "coverageComplete": footer is not None and not any((gaps, incomplete, footer["droppedPolls"], footer["droppedBoundaries"])),
        "lastObservedNs": max(seen_times, default=header["captureStartedNs"]),
        "polls": len(polls), "boundaries": boundaries, "captureGaps": gaps,
        "pollGaps": [{"startNs": a, "endNs": b} for a, b in pairwise(polls)
                     if b - a > 1.5 * header["nominalPollNs"]],
        "readingCounts": dict(Counter(row["metric"] for row in readings)),
        "incompleteIntervals": incomplete,
    }
    return metadata, polls, readings, intervals


def position(interval):
    return interval["endNs"] if interval["startNs"] is None else interval["startNs"]


def perfetto(metadata, readings, intervals):
    trace = Trace(BOOTTIME_CLOCK_ID)
    root = trace.track("Trollm worker " + metadata["workerId"])
    capture = trace.track("Capture coverage", parent=root)
    modern = metadata["format"] == TRACE_FORMAT
    if modern:
        trace.clock_sample(metadata)
        if "endClock" in metadata:
            trace.clock_sample(metadata["endClock"])
    args = {
        "capture_closed": metadata["closed"], "capture_complete": metadata["coverageComplete"],
        "dropped_polls": metadata["droppedPolls"], "dropped_boundaries": metadata["droppedBoundaries"],
        "observed_polls": metadata["polls"], "poll_gaps": len(metadata["pollGaps"]),
        "incomplete_intervals": metadata["incompleteIntervals"],
    }
    for key in ("runId", "workerId", "workerIndex", "flowSha256", "packSha256", "resumed", "clockUncertaintyNs"):
        args[key] = metadata.get(key)
    trace.event(capture, metadata["captureStartedNs"], 1, name="Hardware capture", args=args)
    if metadata["closed"]:
        trace.event(capture, metadata["captureEndedNs"], 2)
        if not metadata["coverageComplete"]:
            trace.event(capture, metadata["captureEndedNs"], 3, name="Incomplete coverage")
    else:
        trace.event(capture, metadata["lastObservedNs"], 3, name="Interrupted capture · end unknown")
    for gap in metadata["pollGaps"]:
        trace.event(capture, gap["startNs"], 3, name="Long poll gap", args=gap)
    for gap in metadata["captureGaps"]:
        trace.event(capture, gap["timestampNs"], 3, name="Capture loss", args=gap)

    # Each child gets an independent arrow. Reusing the parent ID as a flow
    # would connect sibling invocations to one another, including concurrent work.
    children = defaultdict(list)
    destinations = set()
    if modern:
        parents = {r["spanId"]: r for r in intervals if "spanId" in r and r["startNs"] is not None}
        for row in intervals:
            parent = parents.get(row.get("parentId"))
            if parent and row["startNs"] is not None and row["startNs"] >= parent["startNs"]:
                children[parent["spanId"]].append(row["intervalId"])
                destinations.add(row["intervalId"])

    lanes = defaultdict(list)
    for row in intervals:
        kind = row["kind"]
        if kind in ("phase", "instant"):
            group, name = row["track"].replace("_", " "), row["label"]
        else:
            group = kind + " " + row["slot"] if kind in ("verify", "load") else kind
            name = " ".join(part for part in (kind, row.get("node"), row.get("slot") or row.get("tool")) if part)
            if not modern:
                name += f' #{row["intervalId"]}'
        if row["status"] in ("complete", "instant"):
            available = lanes[group]
            if available and available[0][0] <= row["startNs"]:
                _, track = heappop(available)
            else:
                track = trace.track(group, parent=root)
            heappush(available, (row["endNs"], track))
        else:
            track = trace.track(group + " incomplete " + str(row["intervalId"]), parent=root)
        args = {key: value for key, value in row.items() if key not in ("startNs", "endNs", "durationNs")}
        event_type = 3 if row["status"] in ("instant", "missing_start") else 1
        trace.event(track, position(row), event_type, name=name, args=args, flows=children.get(row.get("spanId")),
                    terminate=row["intervalId"] if row["intervalId"] in destinations else None)
        if row["status"] == "complete":
            trace.event(track, row["endNs"], 2)
    channels = {}
    for reading in readings:
        channel = (reading["metric"], reading["unit"], reading["source"])
        if channel not in channels:
            channels[channel] = trace.track(f"{channel[0].replace('_', ' ')} [{channel[1]}] · {channel[2]}",
                                             parent=root, unit=channel[1])
        trace.event(channels[channel], reading["timestampNs"], 4, value=reading["value"])
    return trace


def selection(metadata, polls, readings, intervals, interval_id, window_ns):
    matches = [row for row in intervals if row["intervalId"] == interval_id and row["kind"] == "model"]
    if len(matches) != 1:
        raise TraceError("Selection must identify a model interval")
    interval = matches[0]
    start, end = interval["startNs"], interval["endNs"]

    def window(lo, hi):
        actual = [r for r in readings if lo <= r["timestampNs"] < hi]
        poll_times = [ts for ts in polls if lo <= ts < hi]
        coverage = {metric: {"count": len(times), "firstNs": times[0], "lastNs": times[-1],
                             "largestGapNs": max(b - a for a, b in pairwise([lo, *times, hi]))}
                    for metric, times in group_times(actual).items()}
        return {"startNs": lo, "endNs": hi, "pollCount": len(poll_times),
                "largestPollGapNs": max(b - a for a, b in pairwise([lo, *poll_times, hi])),
                "coverage": coverage, "readings": actual}

    complete = start is not None and end is not None
    overlap = [row["intervalId"] for row in intervals if row is not interval and row["status"] == "complete"
               and complete and max(start, row["startNs"]) < min(end, row["endNs"])]
    return {
        "capture": metadata, "model": interval, "overlappingCompleteIntervals": overlap,
        "baseline": window(max(0, start - window_ns), start) if start is not None else None,
        "during": window(start, end) if complete else None,
        "recovery": window(end, min((1 << 63) - 1, end + window_ns)) if end is not None else None,
    }


def group_times(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["metric"]].append(row["timestampNs"])
    return grouped


def safe_csv_value(value):
    # A plan label can be authored by someone other than the reader.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def table(path, columns, rows):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: safe_csv_value(row.get(key)) for key in columns})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timeline", type=Path)
    parser.add_argument("output", type=Path, help="new local directory")
    parser.add_argument("--model-interval", type=int, help="model intervalId from intervals.csv")
    parser.add_argument("--window-seconds", type=int, default=15, help="baseline and recovery window, 0–3600 seconds")
    args = parser.parse_args(argv)
    if not 0 <= args.window_seconds <= 3600:
        parser.error("--window-seconds must be in 0–3600")
    try:
        metadata, polls, readings, intervals = load(read_local(args.timeline, TRACE_BYTES))
        selected = None if args.model_interval is None else selection(
            metadata, polls, readings, intervals, args.model_interval, args.window_seconds * 1_000_000_000)
        trace = perfetto(metadata, readings, intervals)
        os.umask(0o077)
        args.output.mkdir(mode=0o700)
        with (args.output / "timeline.pftrace").open("xb") as stream:
            trace.write(stream)
        table(args.output / "observations.csv", OBSERVATION_COLUMNS, readings)
        columns = INTERVAL_COLUMNS + TRACE_COLUMNS if metadata["format"] == TRACE_FORMAT else INTERVAL_COLUMNS
        table(args.output / "intervals.csv", columns, intervals)
        for name, value in (("capture.json", metadata), ("selection.json", selected)):
            if value is not None:
                with (args.output / name).open("x", encoding="utf-8") as stream:
                    json.dump(value, stream, indent=2, allow_nan=False)
                    stream.write("\n")
    except (OSError, TraceError) as error:
        print(f"Hardware timeline export: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
