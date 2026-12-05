#!/usr/bin/env python3
"""Verify reviewed Android segment files offline without printing their content."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_metrics import context_key  # noqa: E402
from run_evidence import (  # noqa: E402
    EvidenceError, MAX_JOURNAL, MAX_LINE, check_io, coverage, digest, document, is_digest, local_file,
    read_capture_bytes, require, uint,
)

FORMAT = "trollm.android-segmented-diagnostic.v1"
MAX_PART = 256 * 1024
MAX_MANIFEST = 256 * 1024
MIB = 1024 * 1024
RUN = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
QUOTAS = {"receipts": MIB, "requests": 2 * MIB, "main": MIB, "proxy": MIB}
BUDGETS = {
    "compact": QUOTAS,
    "extended": {"receipts": 4 * MIB, "requests": 32 * MIB, "main": 16 * MIB, "proxy": 12 * MIB},
}


def fields(obj, expected):
    require(isinstance(obj, dict) and set(obj) == set(expected), "Invalid archive record shape.")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read_bounded(path, limit):
    with local_file(path, limit) as file:
        body = file.read(limit + 1)
    require(len(body) <= limit, "Archive file exceeds its byte bound.")
    return body


def identity(manifest):
    fields(manifest, ("format", "runId", "workerId", "flowSha256", "installationSha256", "level", "budget",
                      "casePackSha256", "models", "workerState", "streams"))
    require(manifest["format"] == FORMAT
            and all(isinstance(manifest[key], str) and RUN.fullmatch(manifest[key]) for key in ("runId", "workerId"))
            and all(is_digest(manifest[key]) for key in ("flowSha256", "installationSha256"))
            and manifest["level"] in ("content", "receipts") and manifest["budget"] in BUDGETS
            and (manifest["casePackSha256"] is None or is_digest(manifest["casePackSha256"]))
            and isinstance(manifest["models"], list) and len(manifest["models"]) <= 128
            and all(isinstance(model, dict) and is_digest(model.get("modelSha256"))
                    and is_digest(model.get("slotSha256")) for model in manifest["models"])
            and manifest["workerState"] in ("interrupted", "paused", "running", "succeeded", "failed", "cancelled", "worker-error"),
            "Invalid archive identity or worker state.")
    fields(manifest["streams"], QUOTAS if manifest["level"] == "content" else ["receipts"])


def stream_rows(directory, stream, meta, quota):
    fields(meta, ("firstSequenceExclusive", "lastObservedSeq", "bytes", "quotaBytes", "omitted", "parts"))
    start, last = meta["firstSequenceExclusive"], meta["lastObservedSeq"]
    require(uint(meta["omitted"]) and uint(meta["bytes"]) and meta["bytes"] <= quota
            and meta["quotaBytes"] == quota and isinstance(meta["parts"], list)
            and len(meta["parts"]) <= quota // (MAX_PART // 2) + 1, "Invalid stream bounds.")
    if start is None:
        require(last is None and meta["bytes"] == 0 and meta["omitted"] == 0 and not meta["parts"],
                "Archive exposes records outside a verified scope.")
        return
    require(uint(start) and uint(last) and last >= start, "Invalid stream watermark.")
    previous = start
    observed_bytes = count = 0
    for index, part in enumerate(meta["parts"], 1):
        fields(part, ("file", "bytes", "sha256", "records", "firstSeq", "lastSeq"))
        filename = f"{stream}-{index:03}.jsonl"
        require(part["file"] == filename and uint(part["bytes"]) and 0 < part["bytes"] <= MAX_PART
                and is_digest(part["sha256"]) and uint(part["records"]) and part["records"] > 0
                and uint(part["firstSeq"]) and uint(part["lastSeq"])
                and previous < part["firstSeq"] <= part["lastSeq"] <= last, "Invalid archive part metadata.")
        raw = read_bounded(directory / filename, MAX_PART)
        require(len(raw) == part["bytes"] and raw.endswith(b"\n") and sha(raw) == part["sha256"],
                "Archive part has a corrupt or incomplete tail.")
        observed_bytes += len(raw)
        rows = raw.split(b"\n")[:-1]
        require(len(rows) == part["records"], "Archive part record count differs.")
        for i, line in enumerate(rows):
            entry = document(line)
            fields(entry, ("stream", "seq", "originalSha256", "redactedFields", "data"))
            seq = entry["seq"]
            require(entry["stream"] == stream and uint(seq) and previous < seq <= last
                    and is_digest(entry["originalSha256"]) and uint(entry["redactedFields"])
                    and isinstance(entry["data"], dict), "Invalid archive row or stream sequence.")
            if i == 0:
                require(seq == part["firstSeq"], "First archive sequence differs.")
            previous = seq
            count += 1
            yield entry
        require(previous == part["lastSeq"], "Last archive sequence differs.")
    require(observed_bytes == meta["bytes"] and count + meta["omitted"] <= last - start,
            "Archive stream totals differ.")


def compare_request(req, receipt):
    body, reply = req["request"], req["responseText"]
    io_evidence = receipt["modelIo"]
    expected_duration = body["maxDuration"]
    if expected_duration is None:
        expected_duration = {"secs": None, "nanos": None}
    require(receipt["requestPromptSha256"] == digest(body["prompt"])
            and receipt["requestPromptUtf8Bytes"] == len(body["prompt"].encode("utf-8"))
            and receipt["grammarSha256"] == (None if body["grammarGbnf"] is None else digest(body["grammarGbnf"]))
            and io_evidence["maxTokens"] == body["maxTokens"] and io_evidence["maxDuration"] == expected_duration
            and io_evidence["stopSha256"] == [digest(stop) for stop in body["stop"]]
            and io_evidence["response"]["sha256"] == (None if reply is None else digest(reply))
            and io_evidence["response"]["utf8Bytes"] == (None if reply is None else len(reply.encode("utf-8"))),
            "Archived request and numerical receipt differ.")


def verify_source(raw, run_id, expected, projected):
    remaining = set(expected)
    previous = 0
    full = fingerprint_only = 0
    stream = io.BytesIO(raw)
    while line := stream.readline(MAX_LINE + 2):
        require(len(line.removesuffix(b"\n")) <= MAX_LINE, "Original journal line exceeds bound.")
        if not line.strip():
            continue
        event = document(line)
        seq = event.get("seq")
        require(event.get("runId") == run_id and uint(seq) and seq > previous, "Original journal identity or order differs.")
        previous = seq
        if seq not in expected:
            continue
        raw_event = line.removesuffix(b"\n").removesuffix(b"\r")
        require(sha(raw_event) == expected[seq], "Original journal fingerprint differs.")
        remaining.remove(seq)
        archived = projected.get(seq)
        if archived is None:
            # Receipt-only traces bind the source digest and carry no event body.
            fingerprint_only += 1
        elif archived["redactedFields"]:
            fields = ("runId", "seq", "type", "slot", "node", "taskRef", "attemptContext",
                      "modelCallOrdinal", "modelIo", "requestPromptSha256", "requestPromptUtf8Bytes",
                      "grammarSha256", "failed", "finishReason")
            matched = {key: value for key, value in archived["data"].items() if key in fields}
            original = {key: value for key, value in event.items() if key in fields}
            require(canonical(matched) == canonical(original), "Redacted journal identity or model I/O differs.")
            fingerprint_only += 1
        else:
            require(canonical(archived["data"]) == canonical(event), "Archived journal event data differs from original.")
            full += 1
    require(not remaining, "Original journal is missing an archived sequence.")
    return {"full": full, "fingerprintOnly": fingerprint_only}


def coverage_summary(stream, scope, records):
    start, end = scope["firstSequenceExclusive"], scope["lastObservedSeq"]
    gaps = None
    if stream in ("main", "proxy") and start is not None:
        # Historical source journals can contain preexisting gaps. These
        # positions are unknown, separate from explicit capture omissions.
        gaps = end - start - records - scope["omitted"]
    return {
        "firstSequenceExclusive": start, "lastObservedSeq": end,
        "records": records, "omitted": scope["omitted"],
        "bytes": scope["bytes"], "quotaBytes": scope["quotaBytes"],
        "unknownSequenceGaps": gaps, "contiguous": None if gaps is None else gaps == 0,
    }


def read_verified_archive(manifest_path, main=None, proxy=None, *, manifest_sha256=None):
    """Return the verified manifest, bounded records and a content-free report."""
    manifest_path = Path(manifest_path)
    raw_manifest = read_bounded(manifest_path, MAX_MANIFEST)
    checksum = sha(raw_manifest)
    require(manifest_sha256 is None or checksum == manifest_sha256, "Reviewed archive manifest fingerprint differs.")
    manifest = document(raw_manifest)
    identity(manifest)
    run_id = manifest["runId"]
    quotas = BUDGETS[manifest["budget"]]
    rows = {stream: list(stream_rows(manifest_path.parent, stream, meta, quotas[stream]))
            for stream, meta in manifest["streams"].items()}
    receipts = {}
    main_sources, proxy_sources = {}, {}
    for entry in rows["receipts"]:
        seq = entry["seq"]
        require(entry["redactedFields"] == 0 and entry["data"]["seq"] == seq
                and entry["data"]["eventSha256"] == entry["originalSha256"], "Numerical receipt identity differs.")
        receipts[seq] = entry["data"]
        main_sources[seq] = entry["originalSha256"]
    for stream, hashes in (("main", main_sources), ("proxy", proxy_sources)):
        for entry in rows.get(stream, ()):
            seq = entry["seq"]
            event = entry["data"]
            require(event["seq"] == seq and event["runId"] == run_id
                    and hashes.setdefault(seq, entry["originalSha256"]) == entry["originalSha256"],
                    "Archived journal identity differs across projections.")
    calls = []
    fingerprints = {}
    redacted = joined = 0
    for entry in rows.get("requests", ()):
        request = entry["data"]
        fields(request, ("eventSeq", "request", "responseText"))
        require(request["eventSeq"] == entry["seq"], "Archived request sequence differs.")
        if entry["redactedFields"]:
            redacted += 1
            continue
        require(sha(canonical(request)) == entry["originalSha256"], "Unredacted request fingerprint differs.")
        calls.append(request)
        # Reuse the native capture parser per case. Extended segmented budgets
        # can exceed the legacy monolithic capture document's text bound.
        _, case, _ = read_capture_bytes(canonical({
            "format": "trollm.model-call-capture.v1", "runId": run_id,
            "calls": [request], "omittedCalls": 0,
        }))
        fingerprints.update(case)
    capture = (run_id, fingerprints, manifest["streams"].get("requests", {}).get("omitted", 0) + redacted)
    for request in calls:
        if receipt := receipts.get(request["eventSeq"]):
            compare_request(request, receipt)
            joined += 1
    verified_originals = {}
    if main is not None:
        raw = read_bounded(main, MAX_JOURNAL)
        verified_originals["main"] = verify_source(raw, run_id, main_sources,
                                                  {row["seq"]: row for row in rows.get("main", ())})
        report = coverage(io.BytesIO(raw), capture)
        require(report["verifiedRequests"] == len(calls), "Unredacted requests lack verified native receipts.")
        verified_originals["requests"] = {"full": report["verifiedRequests"], "fingerprintOnly": 0}
    if proxy is not None:
        verified_originals["proxy"] = verify_source(read_bounded(proxy, MAX_JOURNAL), run_id, proxy_sources,
                                                   {row["seq"]: row for row in rows.get("proxy", ())})
    report = {
        "streams": {stream: coverage_summary(stream, manifest["streams"][stream], len(records))
                    for stream, records in rows.items()},
        "manifestSha256": checksum, "workerState": manifest["workerState"], "unredactedRequests": len(calls),
        "redactedRequests": redacted, "requestsJoinedToReceipts": joined, "verifiedOriginals": verified_originals,
    }
    return manifest, rows, report


def projected_object(parent, key):
    value = parent.get(key)
    require(value is None or isinstance(value, dict), "Invalid archived model diagnostic shape.")
    return {} if value is None else value


def check_diagnostic_receipt(event, receipt):
    """Compare the source with the Android numerical projection in diagnostic.rs."""
    def compare(raw, saved, key, valid):
        value = raw.get(key)
        expected = value if valid(value) else None
        actual = saved.get(key)
        require(type(actual) is type(expected) and actual == expected,
                "Archived event and numerical receipt diagnostics disagree.")

    for key in ("tokensIn", "tokensOut", "ms"):
        compare(event, receipt, key, uint)

    raw = projected_object(event, "diagnostics")
    saved = projected_object(receipt, "diagnostics")
    for key in ("totalMs", "weightVerifyMs", "loadMs", "prepareMs", "prefillMs", "generationMs"):
        compare(raw, saved, key, uint)
    # Later producer revisions added optional preparation and trace fields.
    # Older projections may omit them. Explicit values, including null, must agree.
    for key, valid in (("preparationWaitMs", uint), ("preparationAsync", lambda value: type(value) is bool),
                       ("traceCallId", trace_id), ("tracePreparationId", trace_id)):
        if key in saved:
            compare(raw, saved, key, valid)

    source_settings = projected_object(raw, "settings")
    settings = projected_object(saved, "settings")
    for key in ("configuredContextTokens", "configuredThreads", "configuredBatchThreads", "batchTokens", "microBatchTokens"):
        compare(source_settings, settings, key, uint)
    compare(source_settings, settings, "engine", lambda value: value in ("llama.cpp", "bitnet-i2s"))
    compare(source_settings, settings, "backend", lambda value: value == "cpu")

    source_capacity = projected_object(event, "capacity")
    capacity = projected_object(receipt, "capacity")
    require(isinstance(event.get("capacity"), dict) == isinstance(receipt.get("capacity"), dict),
            "Archived event and numerical receipt capacity disagree.")
    for key in ("contextTokens", "contextRemaining", "effectiveMaxTokens"):
        compare(source_capacity, capacity, key, uint)


def trace_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def check_event_receipt(event, receipt, *, diagnostics=False):
    """Check overlapping model event and numerical receipt fields."""
    require(event.get("type") == "model_call" and event["seq"] == receipt["seq"],
            "Archived event and numerical receipt disagree.")
    raw_io = check_io(event)
    finish = event.get("finishReason")
    require(finish in (None, "stop", "length", "timeout", "grammar-reject") and (finish is None) == event["failed"],
            "Invalid original model finish.")
    source_reply = raw_io["response"] or {"sha256": None, "utf8Bytes": None}
    outcome = ("response" if finish == "stop" and raw_io["response"] is not None else
               "timeout" if finish == "timeout" else "error")
    ctx = event.get("attemptContext")
    require(context_key(ctx) is not None and isinstance(ctx.get("plan"), str) and ctx["plan"]
            and isinstance(event.get("node"), str) and event["node"] and event["node"] == ctx.get("node")
            and uint(ctx.get("frameDepth"), 32) and ctx["frameDepth"] > 0
            and uint(event.get("modelCallOrdinal")) and event["modelCallOrdinal"] > 0,
            "Archived call lacks its original plan or frame identity.")
    duration = raw_io["maxDuration"] if raw_io["maxDuration"] is not None else {"secs": None, "nanos": None}
    require(receipt.get("modelCallOrdinal") == event["modelCallOrdinal"]
            and receipt.get("slotSha256") == digest(event["slot"]) and receipt.get("failed") is event["failed"]
            and ("finishReason" not in receipt or receipt["finishReason"] == finish)
            and ("trialOutcome" not in receipt or receipt["trialOutcome"] == outcome)
            and receipt.get("taskRefSha256") == digest(event["taskRef"])
            and receipt.get("nodeSha256") == digest(event["node"])
            and receipt.get("requestPromptSha256") == event["requestPromptSha256"]
            and receipt.get("requestPromptUtf8Bytes") == event["requestPromptUtf8Bytes"]
            and receipt.get("grammarSha256") == event["grammarSha256"]
            and receipt["modelIo"]["maxDuration"] == duration
            and receipt["modelIo"]["response"] == source_reply
            and ("firstSampledTokenMs" not in receipt["modelIo"]
                 or receipt["modelIo"]["firstSampledTokenMs"] == raw_io["firstSampledTokenMs"])
            and all(receipt["modelIo"][field] == raw_io[field] for field in ("maxTokens", "stopSha256")),
            "Archived event and numerical receipt disagree.")
    if diagnostics:
        check_diagnostic_receipt(event, receipt)


def join_call(captured, event, receipt, event_sha, model_sha):
    require(event_sha == receipt["eventSha256"] and event["seq"] == captured["eventSeq"],
            "Archived event and numerical receipt disagree.")
    check_event_receipt(event, receipt)
    compare_request(captured, receipt)
    return {
        "request": captured["request"], "event": event, "eventSha256": event_sha,
        "recordedModelSha256": model_sha, "requestSha256": sha(canonical(captured["request"])),
        "caseId": receipt.get("caseId"),
    }


def joined_calls(manifest, rows, slot, *, input_only=False):
    """Join eligible requests. Input-only selection still verifies recorded response evidence."""
    require(manifest["level"] == "content" and slot in ("coder", "reasoner"),
            "Select a reviewed content archive and an eligible model slot.")
    slot_hash = digest(slot)
    models = [model["modelSha256"] for model in manifest["models"] if model["slotSha256"] == slot_hash]
    require(len(models) == 1, "Segmented archive lacks one exact recorded model pin for this slot.")
    receipts = {row["seq"]: row for row in rows["receipts"]}
    events = {row["seq"]: row for row in rows["main"]}
    selected = {}
    for row in rows["requests"]:
        seq = row["seq"]
        numeric, original = receipts.get(seq), events.get(seq)
        if row["redactedFields"] or numeric is None or original is None or original["redactedFields"]:
            continue
        event, receipt = original["data"], numeric["data"]
        captured = row["data"]
        if event.get("type") != "model_call" or event.get("slot") != slot:
            continue
        if not input_only and (event.get("failed") is not False or event.get("finishReason") != "stop"
                               or not isinstance(captured.get("responseText"), str) or not captured["responseText"].strip()):
            continue
        require(original["originalSha256"] == numeric["originalSha256"],
                "Archived event and numerical receipt disagree.")
        selected[seq] = join_call(captured, event, receipt, original["originalSha256"], models[0])
    return selected


def verify(manifest_path, main=None, proxy=None):
    return read_verified_archive(manifest_path, main, proxy)[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--main-journal", type=Path, help="Optional original private main journal")
    parser.add_argument("--proxy-journal", type=Path, help="Optional original private proxy journal")
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.manifest, args.main_journal, args.proxy_journal), sort_keys=True))
    except EvidenceError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        parser.exit(1, "Unable to verify diagnostic archive files.\n")


if __name__ == "__main__":
    main()
