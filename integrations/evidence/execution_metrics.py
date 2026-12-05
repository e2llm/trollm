#!/usr/bin/env python3
"""Export or validate bounded numerical evidence from one terminal execution."""

import argparse
from contextlib import ExitStack
import hashlib
import json
import math
import os
import stat
import struct
from pathlib import Path
import sys
import zipfile
import zlib

if __package__:
    from . import native, protocol
else:
    import native
    import protocol

import run_evidence
import run_metrics


FORMAT = "trollm.execution-metrics.v1"
MAX_BYTES = 65536
MAX_ARCHIVE = 2 * run_evidence.MAX_JOURNAL + 1024 * 1024
MAX_ARCHIVE_MEMBERS = 4096
MAX_DIRECTORY = 4 * 1024 * 1024
ZIP_END = struct.Struct("<4s4H2IH")
ZIP64_LOCATOR = struct.Struct("<4sIQI")
ZIP64_END = struct.Struct("<4sQ2H2I4Q")
ZIP_DIRECTORY_ENTRY = struct.Struct("<4s24xHHH12x")
JOURNAL_FILENAMES = ("events.jsonl", "proxy.events.jsonl")
NUMERIC_BITS = 53  # MLflow stores measurements as doubles.
OUTCOMES = ("succeeded", "failed", "cancelled", "partial", "other")
STREAM_FIELDS = ("sha256", "records", "firstSeq", "lastSeq", "sequenceDiscontinuities")
MUTATION_FIELDS = ("intentRecords", "linkedResultRecords")
STATS = ("known", "unknown", "zero", "sum", "min", "max")
DIRECT_COUNTS = ("directToolSteps", "duplicateDirectToolSteps", "unknownDirectIdentity")
FULL_ATTEMPT_DURATIONS = ("attemptInclusiveNs", "activeNs")
# Freeze the exported v1 vocabulary even if the local summarizer changes.
SUMMARY_GROUPS = ("attempt", "model", "tool", "proxySize", "gateway")
GROUPS = {
    "schemaVersion": (),
    "counts": (
        "records", "malformedRecords", "attempts", "attemptMeasurements", "incompleteAttempts",
        "duplicateAttemptMeasurements", "partialAttemptMeasurements", "modelCalls", "modelFailures",
        "duplicateModelCalls", "asyncPreparationModelCalls", "toolCalls", "toolFailures", "toolIntents",
        "incompleteToolCalls", "duplicateToolCalls", "proxyObservations", "unknownAttemptIdentity",
        "unknownModelIdentity", "unknownToolIdentity", "unknownProxyIdentity",
        "unknownToolIntentIdentity", "matchedMainProxyCalls", "mainCallsWithoutProxy",
        "proxyCallsWithoutMain", "duplicateProxyObservations", "unknownSizeStages",
    ),
    "attempt": (
        "attemptObservedNs", "attemptInclusiveNs", "userHoldNs", "retryWaitNs", "activeObservedNs",
        "activeNs", "eventRecords", "eventRecordBytes", "eventSerializeNs", "eventWriteFlushNs",
        "eventObserverNs", "snapshotAttempts", "snapshotWrites", "snapshotBytes", "snapshotSerializeNs",
        "snapshotWriteRenameNs",
    ),
    "model": (
        "ms", "tokensIn", "tokensOut", "requestPromptUtf8Bytes", "promptAssemblyNs", "promptRenderNs",
        "totalMs", "weightVerifyMs", "loadMs", "preparationWaitMs", "prepareMs", "prefillMs",
        "generationMs",
    ),
    "tool": (
        "ms", "gatewayResultCompactJsonUtf8Bytes", "toolResultContextCandidateUtf8Bytes",
    ),
    "proxySize": (
        "raw_payload", "raw_page", "raw_error_payload", "complete_collection", "selected_page",
        "gateway_result", "failed_result",
    ),
    "gateway": (
        "elapsedMs", "transportMs", "cacheReadMs", "resultAdmissionMs", "resultFinishMs",
    ),
}
PROXY_EVENTS = frozenset((
    "response_size", "http_response_refused", "cache_hit", "cache_miss",
    "fetch_started", "fetch_progress", "fetch_complete", "served_from_file",
    "shaped_to_file", "mutation_passthrough", "live_call", "local_call",
))
SHARED_EVENTS = PROXY_EVENTS & run_evidence.MAIN_EVENTS
require = protocol.require


def exact_integer(value):
    return protocol.uint(value, NUMERIC_BITS)


def validate_stream(stream, *, main):
    protocol.fields(stream, STREAM_FIELDS)
    records, first, last, gaps = (stream[key] for key in STREAM_FIELDS[1:])
    require(protocol.is_digest(stream["sha256"]) and exact_integer(records) and exact_integer(gaps)
            and (not main or records >= 2), "Invalid execution stream receipt.")
    if records == 0:
        require(first is None and last is None and gaps == 0, "Invalid empty execution stream receipt.")
        return
    require(exact_integer(first) and exact_integer(last) and 0 < first <= last, "Invalid execution stream sequence.")
    leading_gap = int(first != 1)
    missing = last - first + 1 - records
    require(missing >= 0 and leading_gap + (missing > 0) <= gaps <= leading_gap + min(missing, records - 1),
            "Execution stream sequence differs from record coverage.")


def stats_coverage(stats):
    protocol.fields(stats, STATS)
    known, unknown, zero, total, minimum, maximum = (stats[key] for key in STATS)
    require(all(exact_integer(value) for value in (known, unknown, zero, total)) and zero <= known,
            "Invalid execution measurement coverage.")
    if known == 0:
        require(total == 0 and minimum is None and maximum is None, "Unobserved measurement carries a value.")
        return unknown
    require(exact_integer(minimum) and exact_integer(maximum) and minimum <= maximum
            and (minimum == 0) == (zero > 0) and (maximum == 0) == (zero == known),
            "Execution measurement extrema differ from coverage.")
    if known == 1:
        require(minimum == maximum == total, "Invalid single execution measurement.")
    elif maximum == 0:
        require(total == 0, "Zero observations carry a nonzero sum.")
    else:
        positive = known - zero
        lower = maximum + (positive - 1) * max(1, minimum)
        upper = maximum * positive if minimum == 0 else minimum + (positive - 1) * maximum
        require(lower <= total <= upper, "Execution measurement sum differs from observed extrema.")
    return known + unknown


def validate_counts(counts, main_records, proxy_records, mutations):
    protocol.fields(counts, GROUPS["counts"], DIRECT_COUNTS)
    require(all(exact_integer(value) for value in counts.values()), "Invalid execution count.")
    direct_count_keys = counts.keys() & set(DIRECT_COUNTS)
    if direct_count_keys:
        require(len(direct_count_keys) == len(DIRECT_COUNTS)
                and 0 < counts["directToolSteps"] <= main_records
                and 0 <= counts["directToolSteps"] - counts["unknownDirectIdentity"] <= counts["attempts"],
                "Invalid direct tool step coverage.")
    require(counts["records"] == main_records + proxy_records and counts["malformedRecords"] == 0
            and counts["duplicateProxyObservations"] == 0 and counts["proxyObservations"] <= proxy_records,
            "Execution counts differ from supplied streams.")
    proxy_counts = ("proxyObservations", "unknownProxyIdentity", "unknownSizeStages",
                    "matchedMainProxyCalls", "proxyCallsWithoutMain")
    require(all(value <= main_records for key, value in counts.items() if key not in ("records", *proxy_counts)),
            "Execution counts exceed main stream coverage.")
    require(counts["partialAttemptMeasurements"] <= counts["attemptMeasurements"]
            and counts["unknownAttemptIdentity"] <= counts["attemptMeasurements"]
            and counts["attempts"] == counts["incompleteAttempts"] + counts["attemptMeasurements"]
            - counts["unknownAttemptIdentity"], "Invalid attempt coverage.")
    require(all(counts[key] <= counts["modelCalls"] for key in
                ("modelFailures", "asyncPreparationModelCalls", "unknownModelIdentity"))
            and (counts["attempts"] > 0 or counts["modelCalls"] == counts["unknownModelIdentity"]),
            "Invalid model call coverage.")
    identified_tools = counts["toolCalls"] - counts["unknownToolIdentity"]
    matched_intents = counts["toolIntents"] - counts["incompleteToolCalls"]
    require(counts["toolFailures"] <= counts["toolCalls"] and identified_tools >= 0
            and counts["incompleteToolCalls"] <= counts["toolIntents"]
            and matched_intents <= identified_tools
            and counts["matchedMainProxyCalls"] + counts["mainCallsWithoutProxy"]
            == identified_tools + counts["incompleteToolCalls"]
            and counts["matchedMainProxyCalls"] + counts["proxyCallsWithoutMain"]
            <= counts["proxyObservations"] - counts["unknownProxyIdentity"],
            "Invalid tool/proxy call coverage.")

    for originals, duplicates, unknown in (
        ("attemptMeasurements", "duplicateAttemptMeasurements", "unknownAttemptIdentity"),
        ("modelCalls", "duplicateModelCalls", "unknownModelIdentity"),
        ("toolCalls", "duplicateToolCalls", "unknownToolIdentity"),
        DIRECT_COUNTS,
    ):
        require(not counts.get(duplicates, 0) or counts[originals] > counts[unknown],
                "Duplicate observations require an identified original.")

    intents = mutations["intentRecords"]
    linked = mutations["linkedResultRecords"]
    duplicates = counts["duplicateToolCalls"]
    identified_failures = max(0, counts["toolFailures"] - counts["unknownToolIdentity"])
    require(counts["toolIntents"] + counts["unknownToolIntentIdentity"] <= intents
            and linked <= intents - counts["unknownToolIntentIdentity"] - counts["incompleteToolCalls"]
            # An error or success can win deduplication. Every duplicate could be a result.
            and linked <= identified_tools - identified_failures + duplicates
            and linked <= matched_intents + duplicates
            and (linked == 0 or matched_intents > 0), "Invalid mutation association coverage.")

    # The terminal record can also supply one attempt measurement.
    raw_attempts = counts["attemptMeasurements"] + counts["duplicateAttemptMeasurements"]
    known_main_rows = (2 + counts["modelCalls"] + counts["duplicateModelCalls"]
                       + counts["toolCalls"] + duplicates
                       + counts.get("directToolSteps", 0) + counts.get("duplicateDirectToolSteps", 0)
                       + intents + max(0, raw_attempts - 1))
    require(known_main_rows <= main_records, "Execution observations exceed main stream coverage.")


def validate_summary(summary, main_records, proxy_records, mutations):
    protocol.fields(summary, GROUPS)
    require(type(summary["schemaVersion"]) is int and summary["schemaVersion"] == 1,
            "Unrecognized execution summary version.")
    counts = summary["counts"]
    validate_counts(counts, main_records, proxy_records, mutations)
    coverage = {}
    for group in SUMMARY_GROUPS:
        optional = ("firstSampledTokenMs",) if group == "model" else ()
        protocol.fields(summary[group], GROUPS[group], optional)
        coverage[group] = {key: stats_coverage(stats) for key, stats in summary[group].items()}
    if "firstSampledTokenMs" in summary["model"]:
        require(summary["model"]["firstSampledTokenMs"]["known"] > 0,
                "First sampled token metric requires an observation.")
    proxy_size = coverage["proxySize"]
    require(sum(proxy_size.values()) + counts["unknownSizeStages"] == counts["proxyObservations"],
            "Proxy size coverage differs from observed records.")
    expected = {"attempt": counts["attemptMeasurements"], "model": counts["modelCalls"], "tool": counts["toolCalls"],
                "gateway": proxy_size["gateway_result"] + proxy_size["failed_result"]}
    for group, observations in expected.items():
        require(all(total == observations for total in coverage[group].values()),
                "Measurement coverage differs from observed records.")
    require(all(summary["attempt"][key]["unknown"] >= counts["partialAttemptMeasurements"]
                for key in FULL_ATTEMPT_DURATIONS), "Partial attempts cannot carry full durations.")


def validate(evidence):
    protocol.fields(evidence, ("format", "executionSha256", "flowSha256", "outcome", "main", "proxy",
                               "mutations", "summary"))
    flow, main, proxy = (evidence[key] for key in ("flowSha256", "main", "proxy"))
    require(evidence["format"] == FORMAT and protocol.is_digest(evidence["executionSha256"])
            and (flow is None or protocol.is_digest(flow)) and evidence["outcome"] in OUTCOMES,
            "Invalid execution metrics format, digest or outcome.")
    validate_stream(main, main=True)
    if proxy is not None:
        validate_stream(proxy, main=False)
        require(main["sha256"] != proxy["sha256"], "Duplicate execution stream digest.")
    mutations = evidence["mutations"]
    protocol.fields(mutations, MUTATION_FIELDS)
    require(all(exact_integer(value) for value in mutations.values()), "Invalid mutation association count.")
    validate_summary(evidence["summary"], main["records"], 0 if proxy is None else proxy["records"], mutations)


def check_wire(raw):
    """Decode and validate an execution archive using unsigned integer tokens."""
    require(len(raw) <= MAX_BYTES, "Execution metrics archive exceeds its limit.")

    def unsigned(token):
        require(not token.startswith("-"), "Expected an unsigned execution integer.")
        return int(token)

    def reject_number(_):
        raise protocol.EvidenceError("Expected an unsigned execution integer.")

    try:
        evidence = json.loads(raw.decode("utf-8"), object_pairs_hook=run_evidence.unique_keys,
                              parse_int=unsigned, parse_float=reject_number, parse_constant=reject_number)
        validate(evidence)
    except protocol.EvidenceError:
        raise
    except (UnicodeError, ValueError, RecursionError):
        raise protocol.EvidenceError("Invalid execution metrics JSON.") from None
    return evidence


def metrics_and_pins(evidence):
    """Return fixed provenance tags and only observed aggregates and coverage."""
    validate(evidence)
    tags = {
        "trollm.measurement_source": "operator-supplied-execution-journals",
        "trollm.execution_sha256": evidence["executionSha256"],
        "trollm.execution_outcome": evidence["outcome"],
    }
    if evidence["flowSha256"] is not None:
        tags["trollm.flow_sha256"] = evidence["flowSha256"]
    metrics = {}
    for name in ("main", "proxy"):
        stream = evidence[name]
        if stream is not None:
            tags[f"trollm.{name}_sha256"] = stream["sha256"]
            for key in STREAM_FIELDS[1:]:
                if stream[key] is not None:
                    metrics[f"execution.{name}.{key}"] = stream[key]
    mutations = evidence["mutations"]
    metrics.update({f"execution.mutations.{key}": value for key, value in mutations.items()})
    metrics["execution.mutations.withoutLinkedResult"] = mutations["intentRecords"] - mutations["linkedResultRecords"]
    summary = evidence["summary"]
    metrics.update({f"execution.counts.{key}": value for key, value in summary["counts"].items()})
    for group in SUMMARY_GROUPS:
        for key, stats in summary[group].items():
            for stat in STATS if stats["known"] else STATS[:3]:
                metrics[f"execution.{group}.{key}.{stat}"] = stats[stat]
    return tags, metrics


def check_context(event, key, *, call):
    if event.get(key) is None:
        return
    context = run_metrics.context_key(event[key], call=call)
    require(context is not None and protocol.ID.fullmatch(context[0])
            and all(protocol.uint(value) for value in context[1:]), "Invalid journal observation identity.")


class Journal:
    def __init__(self, stream, *, main=None):
        self.stream = stream
        self.main = main
        self.run_id = None
        self.root_plan = self.flow_sha = self.outcome = None
        self.digest = hashlib.sha256()
        self.size = self.records = self.previous = self.discontinuities = 0
        self.first = None
        self.intents = {}
        self.linked_intents = set()

    def __iter__(self):
        if self.main is not None:
            self.run_id = self.main.run_id
        while line := self.stream.readline(run_evidence.MAX_LINE + 2):
            self.size += len(line)
            require(len(line.removesuffix(b"\n")) <= run_evidence.MAX_LINE
                    and self.size <= run_evidence.MAX_JOURNAL, "Journal exceeds its byte limits.")
            self.digest.update(line)
            if not line.strip():
                continue
            try:
                event = run_evidence.document(line)
            except protocol.EvidenceError:
                raise
            except (ValueError, RecursionError):
                raise protocol.EvidenceError("Invalid native journal JSON.") from None
            self.observe(event)
            yield line
        require(self.main is not None or self.outcome is not None, "Expected a terminal main journal.")

    def observe(self, event):
        seq, event_type, ts = (event.get(key) for key in ("seq", "type", "ts"))
        require(exact_integer(seq) and seq > self.previous, "Invalid journal sequence.")
        require(type(ts) in (int, float) and math.isfinite(ts), "Invalid journal timestamp.")
        proxy = self.main is not None
        types = PROXY_EVENTS if proxy else run_evidence.MAIN_EVENTS
        require(isinstance(event_type, str) and event_type in types, "Unexpected journal event type.")
        if proxy:
            require(all(event.get(key) is None for key in ("attemptContext", "callContext", "modelCallOrdinal")),
                    "Unexpected main observation identity in the proxy journal.")
        if event_type in SHARED_EVENTS:
            # These names exist in both native vocabularies. Proxy records
            # carry top-level server and tool names, unlike native main rows.
            proxy_shape = all(isinstance(event.get(key), str) for key in ("server", "tool"))
            require(proxy_shape == proxy, "Unexpected journal event stream.")
        identity = event.get("runId")
        if self.run_id is None:
            require(isinstance(identity, str) and 0 < len(identity) <= 128 and identity.isprintable()
                    and not any(char.isspace() for char in identity), "Invalid journal run identity.")
            self.run_id = identity
        require(identity == self.run_id, "Journal run identity mismatch.")
        check_context(event, "attemptContext", call=False)
        check_context(event, "callContext", call=True)
        check_context(event, "call_context", call=True)
        if event.get("modelCallOrdinal") is not None:
            require(protocol.uint(event["modelCallOrdinal"]) and event["modelCallOrdinal"] > 0,
                    "Invalid journal model call ordinal.")
        if not proxy:
            self.observe_main(event_type, event)

        self.records += 1
        self.discontinuities += seq != self.previous + 1
        if self.first is None:
            self.first = seq
        self.previous = seq

    def observe_main(self, event_type, event):
        require(self.outcome is None, "Unexpected record after the terminal event.")
        require(self.records != 0 or event_type == "run_started", "Expected a starting main journal record.")
        measurement = event.get("measurement")
        if isinstance(measurement, dict) and measurement.get("boundarySnapshotIncluded") is False:
            require(all(measurement.get(key) is None for key in FULL_ATTEMPT_DURATIONS),
                    "Partial attempts cannot carry full durations.")
        if event_type == "run_started":
            plan = event.get("plan")
            if plan is not None:
                require(isinstance(plan, str) and bool(plan) and self.root_plan in (None, plan),
                        "Invalid or conflicting root plan identity.")
                self.root_plan = plan
            self.pin_flow(event.get("sha256"))
        elif event_type == "plan_loaded" and self.root_plan is not None and event.get("plan") == self.root_plan:
            self.pin_flow(event.get("sha256"))
        elif event_type == "run_ended":
            outcome = event.get("outcome")
            require(isinstance(outcome, str) and bool(outcome.strip()), "Missing terminal run outcome.")
            self.outcome = outcome if outcome in OUTCOMES else "other"
        elif event_type == "tool_call_intent":
            self.intents[event["seq"]] = (native.association(event), event.get("argsSha256"))
        elif event_type == "tool_call_result" and event.get("intentSeq") is not None:
            reference = event["intentSeq"]
            require(protocol.uint(reference) and reference > 0, "Invalid tool result reference.")
            original, args_sha = self.intents.get(reference, (None, None))
            if (original is not None and original == native.association(event) and protocol.is_digest(args_sha)
                    and args_sha == event.get("argsHash")):
                require(reference not in self.linked_intents, "Ambiguous mutation result reference.")
                self.linked_intents.add(reference)

    def pin_flow(self, digest):
        if digest is not None:
            require(protocol.is_digest(digest) and self.flow_sha in (None, digest), "Invalid or conflicting root flow digest.")
            self.flow_sha = digest

    def receipt(self):
        return dict(sha256=self.digest.hexdigest(), records=self.records, firstSeq=self.first,
                    lastSeq=self.previous or None, sequenceDiscontinuities=self.discontinuities)


def file_signature(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def check_stable(path, stream, signature):
    require(file_signature(os.fstat(stream.fileno())) == signature
            and file_signature(os.stat(path, follow_symlinks=False)) == signature,
            "Execution input changed during export.")


def build(main_path, proxy_path=None):
    """Read each explicitly supplied regular journal once."""
    paths = [main_path] if proxy_path is None else [main_path, proxy_path]
    with ExitStack() as stack:
        streams = [stack.enter_context(run_evidence.local_file(path, run_evidence.MAX_JOURNAL)) for path in paths]
        signatures = [file_signature(os.fstat(stream.fileno())) for stream in streams]
        require(len(streams) == 1 or signatures[0][:2] != signatures[1][:2], "Duplicate execution input file.")
        evidence = summarize_journals(streams, [signature[2] for signature in signatures])
        for path, stream, signature in zip(paths, streams, signatures):
            check_stable(path, stream, signature)
    return evidence


def archive_members(archive):
    entries = archive.infolist()
    require(len(entries) <= MAX_ARCHIVE_MEMBERS, "Execution ZIP archive has too many members.")
    selected = {}
    for entry in entries:
        name = entry.filename
        basename = name.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        if basename not in JOURNAL_FILENAMES:
            continue
        path = name.split("/")
        mode = stat.S_IFMT(entry.external_attr >> 16)
        require(basename not in selected and name == entry.orig_filename and "\\" not in name
                and all(part not in ("", ".", "..") and ":" not in part and part.isprintable() for part in path)
                and mode in (0, stat.S_IFREG) and not entry.external_attr & 0x10
                and not entry.flag_bits & 1 and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and entry.file_size <= run_evidence.MAX_JOURNAL and entry.compress_size <= MAX_ARCHIVE,
                "Invalid or ambiguous execution ZIP journal member.")
        selected[basename] = entry
    main, proxy = (selected.get(name) for name in JOURNAL_FILENAMES)
    require(main is not None and (proxy is None or main.filename.split("/")[:-1] == proxy.filename.split("/")[:-1]),
            "Expected a main journal and at most one sibling proxy journal in the execution ZIP archive.")
    return [main] if proxy is None else [main, proxy]


def build_archive(path):
    """Read only the selected members of a bounded regular execution ZIP archive."""
    with run_evidence.local_file(path, MAX_ARCHIVE) as source:
        signature = file_signature(os.fstat(source.fileno()))
        try:
            check_archive_directory(source, signature[2])
            with zipfile.ZipFile(source) as archive, ExitStack() as stack:
                members = archive_members(archive)
                streams = [stack.enter_context(archive.open(member)) for member in members]
                evidence = summarize_journals(streams, [member.file_size for member in members])
        except (zipfile.BadZipFile, RuntimeError, EOFError, struct.error, zlib.error):
            raise protocol.EvidenceError("Invalid execution ZIP archive.") from None
        check_stable(path, source, signature)
    return evidence


def check_archive_directory(source, size):
    """Bound the central index before ZipFile allocates one object per entry."""
    # The end record may be followed by a 16-bit ZIP comment.
    tail_start = max(0, size - ZIP_END.size - 65535)
    source.seek(tail_start)
    tail = source.read(size - tail_start)
    offset = tail.rfind(b"PK\x05\x06")
    message = "Invalid or oversized execution ZIP directory."
    require(offset >= 0 and offset + ZIP_END.size <= len(tail), message)
    _, disk, directory_disk, here, count, length, start, comment = ZIP_END.unpack_from(tail, offset)
    require(offset + ZIP_END.size + comment == len(tail), message)
    end = tail_start + offset
    if end >= ZIP64_LOCATOR.size:
        source.seek(end - ZIP64_LOCATOR.size)
        magic, end_disk, end64, disks = ZIP64_LOCATOR.unpack(source.read(ZIP64_LOCATOR.size))
        if magic == b"PK\x06\x07":
            require(end_disk == 0 and disks == 1 and end64 + ZIP64_END.size == end - ZIP64_LOCATOR.size, message)
            source.seek(end64)
            magic, payload, _, _, disk, directory_disk, here, count, length, start = ZIP64_END.unpack(
                source.read(ZIP64_END.size))
            require(magic == b"PK\x06\x06" and payload == ZIP64_END.size - 12, message)
            end = end64
    require(disk == directory_disk == 0 and 0 < here == count <= MAX_ARCHIVE_MEMBERS
            and length <= MAX_DIRECTORY and start + length == end, message)
    source.seek(start)
    directory = source.read(length)
    cursor = 0
    for _ in range(count):
        require(cursor + ZIP_DIRECTORY_ENTRY.size <= len(directory), message)
        magic, name, extra, comment = ZIP_DIRECTORY_ENTRY.unpack_from(directory, cursor)
        require(magic == b"PK\x01\x02", message)
        cursor += ZIP_DIRECTORY_ENTRY.size + name + extra + comment
    require(cursor == len(directory), message)


def summarize_journals(streams, sizes):
    """Use the native numeric report on the same exact bytes that we fingerprint."""
    main = Journal(streams[0])
    proxy = Journal(streams[1], main=main) if len(streams) == 2 else None
    journals = [main] if proxy is None else [main, proxy]
    summary = run_metrics.summarize(journals)
    require(all(journal.size == size for journal, size in zip(journals, sizes)),
            "Execution input size changed during export.")
    evidence = {
        "format": FORMAT,
        "executionSha256": hashlib.sha256(FORMAT.encode() + b"\0" + main.run_id.encode("utf-8")).hexdigest(),
        "flowSha256": main.flow_sha,
        "outcome": main.outcome,
        "main": main.receipt(),
        "proxy": proxy.receipt() if proxy is not None else None,
        "mutations": dict(intentRecords=len(main.intents), linkedResultRecords=len(main.linked_intents)),
        "summary": summary,
    }
    validate(evidence)
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("main", type=Path, nargs="?", help="terminal main events.jsonl")
    source.add_argument("--archive", type=Path, help="ZIP with a main journal and optional sibling proxy")
    parser.add_argument("--proxy", type=Path, help="optional proxy.events.jsonl for the same run")
    parser.add_argument("--output", type=Path, required=True, help="new private numerical JSON file")
    args = parser.parse_args()
    if args.archive is not None and args.proxy is not None:
        parser.error("--proxy can only be used with the main journal file")
    try:
        evidence = build_archive(args.archive) if args.archive is not None else build(args.main, args.proxy)
        raw = (json.dumps(evidence, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
        check_wire(raw)
        protocol.write_new_private(args.output, raw)
        print(json.dumps({"sha256": hashlib.sha256(raw).hexdigest(),
                          "records": evidence["summary"]["counts"]["records"]}, sort_keys=True))
    except protocol.EvidenceError as error:
        print(f"Execution export failed: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        print("Execution export failed: unreadable or invalid input or output.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
