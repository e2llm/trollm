#!/usr/bin/env python3
"""Convert an Android worker's hardware timeline to local Perfetto and CSV files."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
import csv
from heapq import heappop, heappush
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
FILE_BYTES = 6 * 1024 * 1024
RECORD_BYTES = 4096
KINDS = {"node", "tool", "model", "verify", "load"}
METRICS = {
    "battery_temperature", "battery_voltage", "battery_current", "battery_charge", "battery_energy",
    "battery_charging", "battery_plugged", "thermal_status", "thermal_headroom", "process_pss",
    "process_peak_rss", "process_cpu_time", "memory_available",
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


def boundary(row):
    kind = matching(row["kind"], "|".join(sorted(KINDS)))
    edge = matching(row["edge"], "start|end")
    parsed = {"kind": kind, "timestampNs": integer(row["timestampNs"])}
    if kind in {"node", "tool", "model"}:
        parsed["epoch"] = uuid(row["epoch"])
        if not isinstance(row["frames"], list) or not row["frames"]:
            raise ValueError()
        parsed["frames"] = "/".join(str(integer(frame)) for frame in row["frames"])
        parsed["attempt"] = integer(row["attempt"])
        parsed["node"] = label(row["node"])
        parsed["plan"] = label(row["plan"])
        if "task" in row:
            parsed["task"] = label(row["task"])
    if kind in {"tool", "model"}:
        parsed["ordinal"] = integer(row["ordinal"])
    if kind == "tool" and "tool" in row:
        parsed["tool"] = label(row["tool"])
    if kind in {"model", "verify", "load"}:
        parsed["slot"] = label(row["slot"])
    for field in ("journalSeq", "tokensIn", "tokensOut"):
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


def load(raw):
    if len(raw) > FILE_BYTES:
        raise TraceError("Timeline exceeds the worker byte limit")
    lines = raw.split(b"\n")
    partial_tail = bool(lines.pop())
    header = None
    footer = None
    polls = []
    readings = []
    endpoints = defaultdict(dict)
    for number, line in enumerate(lines, 1):
        try:
            if not line or len(line) >= RECORD_BYTES or footer is not None:
                raise ValueError()
            row = json.loads(line)
            kind = row["type"]
            if number == 1 and kind == "header":
                if row["format"] != FORMAT or row["clock"] != "boottime_ns":
                    raise ValueError()
                header = {
                    "format": FORMAT, "clock": "boottime_ns",
                    "runId": uuid(row["runId"]), "workerId": uuid(row["workerId"]),
                    **{name: integer(row[name]) for name in (
                        "resolutionNs", "captureStartedNs", "nominalPollNs", "headroomPollNs",
                        "pollLimit", "boundaryLimit", "byteLimit",
                    )},
                }
                if not all(header[field] > 0 for field in ("resolutionNs", "nominalPollNs", "headroomPollNs")):
                    raise ValueError()
            elif header is None:
                raise ValueError()
            elif kind == "boundary":
                key, edge, parsed = boundary(row)
                if edge in endpoints[key]:
                    raise ValueError()
                endpoints[key][edge] = parsed
            elif kind == "poll":
                started, observed = poll(row)
                polls.append(started)
                readings.extend(observed)
            elif kind == "end":
                footer = {field: integer(row[field]) for field in ("captureEndedNs", "droppedPolls", "droppedBoundaries")}
            else:
                raise ValueError()
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            raise TraceError(f"Invalid hardware timeline record {number}") from None
    if header is None or (footer is not None and partial_tail):
        raise TraceError("Hardware timeline has an invalid header or footer")
    ids = {field: header[field] for field in ("runId", "workerId")}
    for row in readings:
        row.update(ids)
    polls.sort()
    readings.sort(key=lambda row: (row["timestampNs"], row["metric"], row["source"]))
    times = [row["timestampNs"] for row in readings]
    intervals = []
    for pair in endpoints.values():
        start, end = pair.get("start"), pair.get("end")
        row = (start or end).copy()
        row.pop("timestampNs")
        row.pop("journalSeq", None)
        begin = start["timestampNs"] if start else None
        finish = end["timestampNs"] if end else None
        if begin is not None and finish is not None and finish < begin:
            raise TraceError("Hardware timeline interval runs backwards")
        if start and end and any(start.get(k) != end.get(k) for k in ("plan", "node", "task", "tool")):
            raise TraceError("Hardware timeline interval identity changed")
        if end:
            for field in ("returned", "finish", "verifiedWeightSha256", "traceCallId", "tracePreparationId", "tokensIn", "tokensOut"):
                row[field] = end.get(field)
        row.update(ids, startNs=begin, endNs=finish,
                   status="complete" if start and end else ("missing_end" if start else "missing_start"),
                   precedingJournalSeq=start and start.get("journalSeq"),
                   endJournalSeq=end and end.get("journalSeq"))
        if start and end:
            row.update(durationNs=finish - begin, observations=bisect_left(times, finish) - bisect_left(times, begin))
        intervals.append(row)
    intervals.sort(key=lambda row: (position(row), row["kind"], row.get("attempt", 0), row.get("ordinal", 0)))
    for index, row in enumerate(intervals, 1):
        row["intervalId"] = index
    endpoints_ns = [edge["timestampNs"] for pair in endpoints.values() for edge in pair.values()]
    seen_times = [*polls, *times, *endpoints_ns]
    if seen_times and (min(seen_times) < header["captureStartedNs"]
                       or footer is not None and max(seen_times) > footer["captureEndedNs"]):
        raise TraceError("An observation falls outside the worker clock segment")
    if footer is not None and footer["captureEndedNs"] < header["captureStartedNs"]:
        raise TraceError("Hardware timeline footer precedes its header")
    metadata = {
        **header, **(footer or {"captureEndedNs": None, "droppedPolls": None, "droppedBoundaries": None}),
        "complete": footer is not None,
        "polls": len(polls),
        "pollGaps": [{"startNs": a, "endNs": b} for a, b in pairwise(polls)
                     if b - a > 1.5 * header["nominalPollNs"]],
        "readingCounts": dict(Counter(row["metric"] for row in readings)),
        "incompleteIntervals": sum(row["status"] != "complete" for row in intervals),
    }
    return metadata, polls, readings, intervals


def position(interval):
    return interval["endNs"] if interval["startNs"] is None else interval["startNs"]


def perfetto(metadata, readings, intervals):
    trace = Trace(BOOTTIME_CLOCK_ID)
    root = trace.track("Trollm worker " + metadata["workerId"])
    capture = trace.track("Capture coverage", parent=root)
    trace.event(capture, metadata["captureStartedNs"], 1, name="Hardware capture", args={
        "capture_complete": metadata["complete"],
        "dropped_polls": metadata["droppedPolls"],
        "dropped_boundaries": metadata["droppedBoundaries"],
        "observed_polls": metadata["polls"],
        "poll_gaps": len(metadata["pollGaps"]),
    })
    if metadata["captureEndedNs"] is not None:
        trace.event(capture, metadata["captureEndedNs"], 2)
    for gap in metadata["pollGaps"]:
        trace.event(capture, gap["startNs"], 3, name="Long poll gap", args=gap)

    lanes = defaultdict(list)
    for row in intervals:
        # Known call families are serialized; verify/load use one track per
        # slot. Use separate tracks for incomplete intervals so loss does
        # not cause Perfetto to pair one invocation with another.
        kind = row["kind"]
        group = kind if kind in ("model", "node", "tool") else kind + " " + row["slot"]
        if row["status"] == "complete":
            available = lanes[group]
            if available and available[0][0] <= row["startNs"]:
                _, track = heappop(available)
            else:
                track = trace.track(group, parent=root)
            heappush(available, (row["endNs"], track))
        else:
            track = trace.track(group + " incomplete " + str(row["intervalId"]), parent=root)
        args = {key: value for key, value in row.items() if key not in ("startNs", "endNs", "durationNs")}
        name = " ".join(part for part in (kind, row.get("node"), row.get("slot") or row.get("tool"), f'#{row["intervalId"]}') if part)
        trace.event(track, position(row), 3 if row["startNs"] is None else 1, name=name, args=args)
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
        metadata, polls, readings, intervals = load(read_local(args.timeline, FILE_BYTES))
        selected = None if args.model_interval is None else selection(
            metadata, polls, readings, intervals, args.model_interval, args.window_seconds * 1_000_000_000)
        trace = perfetto(metadata, readings, intervals)
        os.umask(0o077)
        args.output.mkdir(mode=0o700)
        with (args.output / "timeline.pftrace").open("xb") as stream:
            trace.write(stream)
        table(args.output / "observations.csv", OBSERVATION_COLUMNS, readings)
        table(args.output / "intervals.csv", INTERVAL_COLUMNS, intervals)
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
