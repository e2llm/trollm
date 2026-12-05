"""Prepare and verify dataset selections from local Android diagnostic checkpoints."""

from pathlib import Path
import os
import sys

from contract import (
    APPROVAL_FORMAT, MAX_DATASET, MAX_PROMPT, MAX_ROWS, MAX_RUNS, PREPARATION_CONSENT,
    bounded, document, encoded, fingerprint, identifier, require, sha, text,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evidence"))
from android_trials import captures, journal_links, trial_outcome  # noqa: E402
from run_evidence import check_bounds, check_io, is_digest, read_capture_bytes, uint  # noqa: E402

REDACTION = "[possible credential withheld]"
NULL_DURATION = {"secs": None, "nanos": None}
NULL_RESPONSE = {"sha256": None, "utf8Bytes": None}


def phone_prompts(raw, path=None):
    """Return eligible local prompts with two matching receipt projections. Never use model answers as labels."""
    run, prompts, links, origin, _ = phone_projections(raw, path, ())
    return run, prompts, links, origin


def check_partial_request(call, prompt_pin, prompt_bytes, grammar_pin, io, *, redacted):
    """Check retained fields even when Android removed the original bytes of a secret."""
    request = call["request"]
    prompt, grammar, stops = request["prompt"], request["grammarGbnf"], request["stop"]

    def matches(value, pin, size=None):
        if value is None:
            return pin is None
        if redacted and value == REDACTION:
            return pin is not None
        return (pin == fingerprint(value) and (size is None or size == len(value.encode("utf-8"))))

    duration = None if io["maxDuration"] == NULL_DURATION else io["maxDuration"]
    require(matches(prompt, prompt_pin, prompt_bytes) and matches(grammar, grammar_pin)
            and request["maxTokens"] == io["maxTokens"] and request["maxDuration"] == duration
            and len(stops) == len(io["stopSha256"])
            and all(matches(value, pin) for value, pin in zip(stops, io["stopSha256"])),
            "Retained phone request disagrees with its model receipt.")
    if "responseText" in call:
        reply = io["response"] or NULL_RESPONSE
        require(matches(call["responseText"], reply["sha256"], reply["utf8Bytes"]),
                "Retained phone response disagrees with its model receipt.")


def check_numerical_receipt(receipt, models, *, linked_event=False):
    io = receipt["modelIo"]
    finish = receipt.get("finishReason")
    slot = receipt.get("slotSha256")
    pins = [model["modelSha256"] for model in models if model["slotSha256"] == slot]
    require(is_digest(slot) and len(pins) == 1 and is_digest(pins[0]) and is_digest(receipt.get("eventSha256"))
            and uint(receipt.get("modelCallOrdinal")) and receipt["modelCallOrdinal"] > 0
            and all(is_digest(receipt.get(key)) for key in ("taskRefSha256", "nodeSha256", "requestPromptSha256"))
            and uint(receipt.get("requestPromptUtf8Bytes")) and "grammarSha256" in receipt
            and (receipt["grammarSha256"] is None or is_digest(receipt["grammarSha256"]))
            and type(receipt.get("failed")) is bool
            and ("finishReason" in receipt or linked_event)
            and ("finishReason" not in receipt or (finish in (None, "stop", "length", "timeout", "grammar-reject")
                 and (finish is None) == receipt["failed"])), "Invalid Android numerical model receipt.")
    duration = None if io["maxDuration"] == NULL_DURATION else io["maxDuration"]
    check_bounds({"maxTokens": io["maxTokens"], "maxDuration": duration})
    reply = io["response"]
    require(isinstance(io["stopSha256"], list) and len(io["stopSha256"]) <= 64
            and all(is_digest(pin) for pin in io["stopSha256"])
            and (io["firstSampledTokenMs"] is None or uint(io["firstSampledTokenMs"]))
            and (reply == NULL_RESPONSE if receipt["failed"] else
                 is_digest(reply["sha256"]) and uint(reply["utf8Bytes"])), "Invalid Android numerical model I/O.")
    if "trialOutcome" in receipt and "finishReason" in receipt:
        require(receipt["trialOutcome"] == trial_outcome(finish, not receipt["failed"]),
                "Invalid Android numerical model outcome.")
    return io


def phone_projections(raw, path, excluded):
    report = document(raw)
    if report.get("format") == "trollm.android-segmented-diagnostic.v1":
        require(path is not None, "A segmented manifest needs its local sibling parts.")
        return segmented_projections(path, sha(raw), excluded)
    numerical_only = bool(excluded) and report.get("level") == "receipts"
    require(report.get("format") == "trollm.android-diagnostic.v1" and (numerical_only or report.get("level") == "content")
            and report.get("nativeRuntime") == "trollm-uniffi", "Select a reviewed Android content checkpoint.")
    run = identifier(report["runId"])
    worker = identifier(report["workerId"])
    require(is_digest(report.get("flowSha256")), "Invalid phone flow identity.")
    installation = report.get("installationSha256")
    require(installation is None or is_digest(installation), "Invalid installation identity in phone report.")
    origin = {"kind": "android-numerical-checkpoint" if numerical_only else "android-content-checkpoint",
              "checkpointSha256": sha(raw), "workerId": worker,
              "entryFlowSha256": report["flowSha256"], "installationSha256": installation}
    receipts = {}
    for row in report["modelCalls"]:
        seq = row["seq"]
        require(uint(seq) and seq > 0 and seq not in receipts, "The phone report has duplicate or invalid receipts.")
        receipts[seq] = row
    if numerical_only:
        require({"content", "contentProvenance", "journals"}.isdisjoint(report)
                and uint(report.get("omittedReceipts")) and len(receipts) <= 128 and list(receipts) == sorted(receipts),
                "Invalid Android numerical checkpoint scope.")
        exclusions = {}
        for seq, receipt in receipts.items():
            if str(seq) in excluded:
                check_numerical_receipt(receipt, report["models"])
                exclusions[str(seq)] = {"eventSha256": receipt["eventSha256"],
                                        "evidenceBasis": "android-checkpoint-model-receipt"}
        return run, {}, {}, origin, exclusions

    content = captures(report)
    inputs = {}
    if report.get("content") is not None or not excluded:
        recorded_run, inputs, _ = read_capture_bytes(encoded(report["content"]))
        require(run == recorded_run, "Phone content belongs to a different run.")
    journal = journal_links(report)
    stream = report["journals"]["main"]
    start, end = stream.get("firstSequenceExclusive"), stream.get("sourceLastSeq")
    require(uint(start) and uint(end) and start <= end, "The phone report lacks a verified capture interval.")
    slots = {entry["slotSha256"]: entry["modelSha256"] for entry in report["models"]}
    require(len(slots) == len(report["models"]) and all(is_digest(pin) for pin in slots.values()),
            "The phone report has an ambiguous model inventory.")
    eligible, links, exclusions = {}, {}, {}
    for seq in sorted(content.keys() | {seq for seq in receipts.keys() | journal.keys() if str(seq) in excluded}):
        rejected = str(seq) in excluded
        if seq not in journal or seq not in receipts:
            require(not rejected, "An excluded phone case lacks a linked main event and numerical receipt.")
            continue
        saved_sha, event = journal[seq]
        prose_reasoner = event.get("slot") == "reasoner" and event.get("grammarSha256") is None
        if not rejected and not prose_reasoner:
            continue
        receipt = receipts[seq]
        native_io = check_io(event)
        slot = fingerprint(event["slot"])
        numeric = receipt["modelIo"]
        same_duration = native_io["maxDuration"] == numeric.get("maxDuration")
        normalized_duration = native_io["maxDuration"] is None and numeric.get("maxDuration") == NULL_DURATION
        require(start < seq <= end and receipt.get("eventSha256") == saved_sha
                and receipt.get("slotSha256") == slot and slot in slots
                and receipt.get("grammarSha256") == event["grammarSha256"]
                and receipt.get("taskRefSha256") == fingerprint(event["taskRef"])
                and receipt.get("nodeSha256") == fingerprint(event["node"])
                and receipt.get("requestPromptSha256") == event["requestPromptSha256"]
                and receipt.get("requestPromptUtf8Bytes") == event["requestPromptUtf8Bytes"]
                and (same_duration or (rejected and normalized_duration))
                and all(native_io[k] == numeric.get(k) for k in ("maxTokens", "stopSha256")),
                "Phone receipt disagrees with the linked model event.")
        if rejected:
            require("grammarSha256" in receipt and "maxDuration" in numeric
                    and all(key not in receipt or receipt[key] == event.get(key)
                        for key in ("failed", "finishReason", "modelCallOrdinal"))
                    and ("trialOutcome" not in receipt or receipt["trialOutcome"] == trial_outcome(
                         event.get("finishReason"), native_io["response"] is not None))
                    and ("firstSampledTokenMs" not in numeric
                         or numeric["firstSampledTokenMs"] == native_io["firstSampledTokenMs"])
                    and ("response" not in numeric or numeric["response"] == native_io["response"]
                         or (native_io["response"] is None and numeric["response"] == NULL_RESPONSE)),
                    "Phone receipt disagrees with the linked model event.")
            if seq in content:
                provenance = report.get("contentProvenance") or {}
                count = provenance.get("redactedFields")
                redacted = (uint(count) and count > 0 and provenance.get("exactReplay") is False
                            and is_digest(provenance.get("canonicalOriginalSha256")))
                check_partial_request(content[seq], event["requestPromptSha256"], event["requestPromptUtf8Bytes"],
                                      event["grammarSha256"], native_io, redacted=redacted)
            exclusions[str(seq)] = {"eventSha256": saved_sha, "evidenceBasis": "android-main-event-and-model-receipt"}
            continue
        call = content[seq]
        length, prompt_pin, grammar_pin, supplied = inputs[seq]
        # An intentionally redacted prompt or stop list cannot substantiate the original request.
        if (length != event["requestPromptUtf8Bytes"] or prompt_pin != event["requestPromptSha256"]
                or grammar_pin is not None or any(native_io[k] != supplied[k] for k in ("maxTokens", "maxDuration", "stopSha256"))):
            continue
        prompt = call["request"]["prompt"]
        if len(prompt.encode("utf-8")) > MAX_PROMPT:
            continue
        key = str(seq)
        eligible[key] = text(prompt, MAX_PROMPT)
        links[key] = {"eventSha256": saved_sha, "modelSha256": slots[receipt["slotSha256"]], "promptSha256": prompt_pin}
    return run, eligible, links, origin, exclusions


def segmented_exclusions(manifest, rows, excluded, check_event_receipt):
    streams = manifest["streams"]
    receipt_scope = streams["receipts"]
    start = receipt_scope["firstSequenceExclusive"]
    end = receipt_scope["lastObservedSeq"]
    if manifest["level"] == "content":
        main, requests = streams["main"], streams["requests"]
        require(main["firstSequenceExclusive"] == requests["firstSequenceExclusive"] == start
                and (start is None or requests["lastObservedSeq"] <= end <= main["lastObservedSeq"]),
                "Android model receipts and journal projections disagree on the worker interval.")

    by_stream = {stream: {row["seq"]: row for row in rows.get(stream, ()) if str(row["seq"]) in excluded}
                 for stream in ("receipts", "main", "requests")}
    receipts, main, requests = (by_stream[stream] for stream in ("receipts", "main", "requests"))
    exclusions = {}
    for seq in receipts.keys() | requests.keys() | main.keys():
        require(seq in receipts, "An excluded Android case lacks a numerical model receipt.")
        row = receipts[seq]
        receipt = row["data"]
        io = check_numerical_receipt(receipt, manifest["models"], linked_event=seq in main)
        basis = "android-segmented-model-receipt"
        if seq in main:
            check_event_receipt(main[seq]["data"], receipt)
            basis = "android-segmented-main-event-and-model-receipt"
        if seq in requests and requests[seq]["redactedFields"]:
            call = requests[seq]["data"]
            read_capture_bytes(encoded({"format": "trollm.model-call-capture.v1", "runId": manifest["runId"],
                                        "calls": [call], "omittedCalls": 0}))
            check_partial_request(call, receipt["requestPromptSha256"], receipt["requestPromptUtf8Bytes"],
                                  receipt["grammarSha256"], io, redacted=True)
        exclusions[str(seq)] = {"eventSha256": row["originalSha256"], "evidenceBasis": basis}
    return exclusions


def segmented_projections(path, pinned_manifest_sha, excluded):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/android"))
    from verify_segment_archive import check_event_receipt, joined_calls, read_verified_archive

    manifest, rows, report = read_verified_archive(path, manifest_sha256=pinned_manifest_sha)
    exclusions = segmented_exclusions(manifest, rows, excluded, check_event_receipt) if excluded else {}
    # Labels come from the reviewer. A captured input remains eligible after a model error.
    reasoner = any(model["slotSha256"] == fingerprint("reasoner") for model in manifest["models"])
    calls = {} if excluded and (manifest["level"] != "content" or not reasoner) else joined_calls(
        manifest, rows, "reasoner", input_only=True
    )
    prompts, links = {}, {}
    for seq, captured in calls.items():
        request = captured["request"]
        prompt = request["prompt"]
        key = str(seq)
        if key in exclusions or request["grammarGbnf"] is not None or len(prompt.encode("utf-8")) > MAX_PROMPT:
            continue
        prompts[key] = text(prompt, MAX_PROMPT)
        links[key] = {
            "eventSha256": captured["eventSha256"], "modelSha256": captured["recordedModelSha256"],
            "promptSha256": fingerprint(prompt), "requestSha256": captured["requestSha256"],
        }
    origin = {
        "kind": "android-worker-projections", "checkpointSha256": report["manifestSha256"],
        "workerId": manifest["workerId"], "entryFlowSha256": manifest["flowSha256"],
        "installationSha256": manifest["installationSha256"], "workerState": manifest["workerState"],
        "scope": report["streams"], "casePackSha256": manifest["casePackSha256"],
    }
    return manifest["runId"], prompts, links, origin, exclusions


def collect(checkpoints, *, excluded=()):
    """Group consenting worker intervals from a single run in main-journal sequence order."""
    run_id = entry = installation = None
    workers, prompts, evidence, origins, exclusions = set(), {}, {}, [], {}
    for source in checkpoints:
        raw, path = source if isinstance(source, tuple) else (source, None)
        run, available, links, origin, excluded_cases = phone_projections(raw, path, excluded)
        require(run_id is None or (run_id == run and entry == origin["entryFlowSha256"]),
                "The selected phone checkpoints belong to different runs or flows.")
        if origin["installationSha256"] is not None:
            require(installation in (None, origin["installationSha256"]), "The phone installation differs across checkpoints.")
            installation = origin["installationSha256"]
        require(origin["workerId"] not in workers
                and (prompts.keys() | exclusions.keys()).isdisjoint(available.keys() | excluded_cases.keys()),
                "Choose one checkpoint per worker with disjoint model-call sequences.")
        require(len(prompts.keys() | exclusions.keys() | available.keys() | excluded_cases.keys()) <= MAX_ROWS,
                "Too many phone cases in one run.")
        run_id, entry = run, origin["entryFlowSha256"]
        workers.add(origin["workerId"])
        prompts.update(available)
        for seq, link in links.items():
            evidence[seq] = {**link, "checkpointSha256": origin["checkpointSha256"]}
        for seq, link in excluded_cases.items():
            exclusions[seq] = {**link, "checkpointSha256": origin["checkpointSha256"], "workerId": origin["workerId"]}
        origins.append(origin)
    return run_id, prompts, evidence, origins, exclusions


def draft(groups, output):
    """Generate a private, explicitly unapproved template with no copies of prompt or response text."""
    require(2 <= len(groups) <= MAX_RUNS and {split for split, _ in groups} == {"train", "test"},
            "Choose bounded, disjoint training and held-out runs.")
    locations, counts, by_run = {}, {}, {}
    count = 0
    for split, path in groups:
        raw = bounded(path, MAX_DATASET)
        run, prompts, _, origin = phone_prompts(raw, path)
        require(prompts, "Select checkpoints containing eligible original prompts.")
        require(locations.setdefault(run, split) == split, "Each phone run belongs to one split.")
        sequences, workers = counts.setdefault(run, (set(), set()))
        require(origin["workerId"] not in workers and sequences.isdisjoint(prompts),
                "Choose one checkpoint per worker with disjoint model-call sequences.")
        count += len(prompts)
        require(count <= MAX_ROWS, "Too many eligible cases for a single draft.")
        sequences.update(prompts)
        workers.add(origin["workerId"])
        by_run.setdefault(run, []).append({"path": os.path.relpath(path.absolute(), output.parent.absolute()),
                                          "sha256": origin["checkpointSha256"]})
    runs = [{"runId": run, "split": locations[run], "source": {"androidDiagnostics": by_run[run]},
             "selections": [{"caseId": key, "scenario": "", "label": "", "reviewed": False}
                            for key in sorted(counts[run][0], key=int)]} for run in by_run]
    return {"format": APPROVAL_FORMAT, "consent": {PREPARATION_CONSENT: False, "reference": ""}, "runs": runs}
