#!/usr/bin/env python3
"""Compare case-level results and measured performance for paired native or Android evaluations."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
from itertools import chain
import json
from pathlib import Path
import sys
import tempfile

import android_trials
import candidate
import hardware_profile
import protocol
from replay import worker_sources
from replay.compare import FINISHES, HOST_SOURCE_KEYS, MAX_CASES, PROBE_METRICS, checkpoint_trial_pins
from run_evidence import EvidenceError, check_bounds, is_digest, local_file, require, uint

sys.path.insert(0, str(protocol.ROOT / "scripts/android"))
import verify_segment_archive as segments  # noqa: E402


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path, limit):
    with local_file(path, limit) as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "Comparison input exceeds its byte limit.")
    return raw


@dataclass
class Block:
    environment: dict
    configurations: dict
    sources: dict
    identities: list
    trials: dict = field(default_factory=lambda: {"baseline": defaultdict(list), "candidate": defaultdict(list)})
    workers: dict = field(default_factory=dict)


def quantiles(values):
    """Nearest-rank quantiles use observed values even for small samples."""
    if not values:
        return None
    values = sorted(values)
    return {name: values[(len(values) * pct + 99) // 100 - 1] for name, pct in (("p50", 50), ("p90", 90))}


def paired_metric(pairs):
    base = quantiles([a for a, _ in pairs])
    other = quantiles([b for _, b in pairs])
    change = None
    if base is not None and base["p50"] > 0:
        ratio = (Decimal(str(other["p50"])) / Decimal(str(base["p50"])) - 1) * 100
        if abs(ratio) <= Decimal(str(sys.float_info.max)):
            change = round(float(ratio), 4)
    return {"pairs": len(pairs), "baseline": base, "candidate": other,
            "candidateMinusBaseline": quantiles([b - a for a, b in pairs]), "changeOfP50Percent": change}


THREAD_SETTINGS = ("configuredThreads", "configuredBatchThreads", "configuredContextTokens", "batchTokens", "microBatchTokens")


def fitness_scope(a, b):
    if "observedSettings" not in a:
        return "matched"
    left, right = a["observedSettings"], b["observedSettings"]
    if any(left[key] is None or right[key] is None for key in THREAD_SETTINGS):
        return "unmeasured-execution-settings"
    if any(left[key] != right[key] for key in THREAD_SETTINGS):
        return "different-execution-settings"
    if left["backend"] != right["backend"] and left["engine"] == right["engine"]:
        return "different-reported-backends"
    if a["preparationAsync"] != b["preparationAsync"]:
        return "different-preparation-observations"
    return "matched"


def summarize(pack, pack_pin, blocks):
    require(bool(blocks), "Supply at least one paired block.")
    profile = blocks[0].environment
    configurations = blocks[0].configurations
    cases = [case["id"] for case in pack["cases"]]
    rows, shared, timing = [], [], []
    measurement_scopes = Counter()
    attempt_count = 0
    totals = {side: Counter() for side in ("baseline", "candidate")}
    finishes = {side: Counter() for side in totals}
    outcomes = {side: Counter() for side in totals}
    seen, requests = set(), {}
    for index, block in enumerate(blocks, 1):
        require(block.environment == profile and block.configurations == configurations,
                "The reported environment or candidate configuration changed across blocks.")
        require(block.sources.get("workerLineageSha256") == blocks[0].sources.get("workerLineageSha256"),
                "Comparison blocks use different original worker events.")
        require(block.sources.get("checkpointSourceSha256") == blocks[0].sources.get("checkpointSourceSha256"),
                "Comparison blocks use different original Android checkpoint evidence.")
        require(not seen.intersection(block.identities) and len(block.identities) == len(set(block.identities)),
                "A source run or replay proof was used more than once.")
        seen.update(block.identities)
        require(len(seen) <= protocol.MAX_RECORDS, "Too many input trials.")
        incomplete_device_run = profile.get("comparison") == "device" and any(
            not side["caseReceiptsComplete"] for side in block.workers.values())
        for case in cases:
            row = {"block": index, "caseId": case}
            for side in totals:
                attempts = block.trials[side].get(case, [])
                row[side] = attempts
                attempt_count += len(attempts)
                require(attempt_count <= protocol.MAX_RECORDS, "Too many selected model calls.")
                totals[side]["attempts"] += len(attempts)
                totals[side]["missing"] += not attempts
                totals[side]["repeated"] += len(attempts) > 1
                for attempt in attempts:
                    require(requests.setdefault(case, attempt["requestFrame"]) == attempt["requestFrame"],
                            "Effective requests differ for the same case.")
                    totals[side]["exact"] += attempt["exact"]
                    finishes[side][attempt["finish"]] += 1
                    outcomes[side][attempt["outcome"]] += 1
            if len(row["baseline"]) == len(row["candidate"]) == 1:
                a, b = row["baseline"][0], row["candidate"][0]
                if profile["kind"] == "native-host":
                    require(a["eventSeq"] == b["eventSeq"], "Native candidates used different original events.")
                shared.append((a, b))
                row["timingScope"] = "incomplete-case-receipts" if incomplete_device_run else fitness_scope(a, b)
                measurement_scopes[row["timingScope"]] += 1
                if row["timingScope"] == "matched":
                    timing.append((a, b))
            rows.append(row)
    measures = sorted({m for row in rows for side in totals for attempt in row[side] for m in attempt["metrics"]})
    results = {}
    for measure in measures:
        samples = [(a, b) for a, b in timing if measure in a["metrics"] and measure in b["metrics"]]
        completed = [(a, b) for a, b in samples if a["outcome"] == b["outcome"] == "response" and a["finish"] == b["finish"] == "stop"]
        results[measure] = {
            "observed": {side: sum(measure in trial["metrics"] for r in rows for trial in r[side]) for side in totals},
            "allMatched": paired_metric([(a["metrics"][measure], b["metrics"][measure]) for a, b in samples]),
            "bothStopped": paired_metric([(a["metrics"][measure], b["metrics"][measure]) for a, b in completed]),
        }
        if profile.get("comparison") == "device":
            same_work = [(a["metrics"][measure], b["metrics"][measure]) for a, b in completed
                         if a["exact"] and b["exact"] and all(
                             uint(a["metrics"].get(key)) and 0 < a["metrics"][key] == b["metrics"].get(key)
                             for key in ("inputTokens", "outputTokens"))]
            results[measure]["bothExactSameTokens"] = paired_metric(same_work)
    quality = {}
    for side, counts in totals.items():
        n = counts["attempts"]
        quality[side] = {"attempted": n, "exact": counts["exact"], "percent": 100 * counts["exact"] / n if n else None,
                         "missingCaseBlocks": counts["missing"], "repeatedCaseBlocks": counts["repeated"],
                         "finishCounts": dict(finishes[side]), "outcomeCounts": dict(outcomes[side])}
    wins = sum(b["exact"] and not a["exact"] for a, b in shared)
    losses = sum(a["exact"] and not b["exact"] for a, b in shared)
    quality["paired"] = {"baselineExact": sum(a["exact"] for a, _ in shared), "candidateExact": sum(b["exact"] for _, b in shared),
                         "wins": wins, "losses": losses, "ties": len(shared) - wins - losses,
                         "differencePercentagePoints": 100 * (wins - losses) / len(shared) if shared else None}
    return {"format": "trollm.paired-measurements.v1", "analyzerSha256": digest(Path(__file__).read_bytes()),
            "quantileMethod": "nearest-rank", "casePackSha256": pack_pin, "environment": profile,
            "configurations": configurations, "labelledCases": len(cases),
            "scenarios": len({c["scenario"] for c in pack["cases"]}), "blocks": len(blocks),
            "expectedCaseBlocks": len(rows), "pairedCaseBlocks": len(shared), "timingScopes": dict(measurement_scopes),
            "semanticQuality": quality, "deviceFitness": results, "perCase": rows,
            "blockEvidence": [{"sources": b.sources, "workers": b.workers} for b in blocks]}


def host_settings(models, sides):
    configurations, sampling = {}, []
    for name, side in sides.items():
        model = models[name]
        settings = model["settings"]
        protocol.identifier(name)
        protocol.label(model["runtimeRevision"])
        protocol.fields(settings, ("contextTokens", "temperature", "topP", "seed", "watchdogSeconds", "probeSha256"))
        require(uint(settings["contextTokens"], 32) and 0 < settings["contextTokens"] <= 32768
                and type(settings["temperature"]) in (int, float) and 0 <= settings["temperature"] <= 2
                and type(settings["topP"]) in (int, float) and 0 < settings["topP"] <= 1
                and uint(settings["seed"], 32) and uint(settings["watchdogSeconds"])
                and 0 < settings["watchdogSeconds"] <= 600 and uint(model["modelBytes"]), "Invalid replay settings.")
        require(is_digest(model["modelSha256"]) and is_digest(settings["probeSha256"])
                and model["settingsSha256"] == digest(protocol.canonical(settings)), "Invalid native model or settings pin.")
        configurations[side] = {"name": name, "modelSha256": model["modelSha256"], "settings": settings,
                                "runtimeRevision": model["runtimeRevision"], "modelBytes": model["modelBytes"]}
        sampling.append({k: v for k, v in settings.items() if k != "probeSha256"})
    require(sampling[0] == sampling[1], "Native sampling or watchdog settings differ.")
    require(configurations["baseline"]["modelSha256"] != configurations["candidate"]["modelSha256"],
            "Choose two distinct native model pins.")
    return configurations, sampling[0]["contextTokens"]


def host_sample(ref, pair, model, context, case, include_wall):
    require(set(pair) == {"semanticQuality", "deviceFitness"}, "A native trial lacks a result or measurement record.")
    result, measured = pair["semanticQuality"], pair["deviceFitness"]
    finish = ref["finish"]
    require(finish in FINISHES | {"launch_error", "watchdog_timeout", "invalid_probe_output", "process_error"},
            "Unknown native finish.")
    expected = {"stop": "response", "timeout": "timeout", "watchdog_timeout": "timeout"}.get(finish, "error")
    require(result["outcome"] == expected and measured.get("state") == "cold"
            and measured["model"] == ref["candidate"] and measured["runtime"] in (None, "llama.cpp", "llama.cpp-bitnet")
            and (finish != "stop" or measured["runtime"] is not None)
            and measured.get("method") == "fresh native host process"
            and measured["contextTokens"] == context
            and set(measured["metrics"]) <= PROBE_METRICS | {"modelBytes"}
            and measured["metrics"].get("modelBytes") == model["modelBytes"], "Native finish or measurement frame differs.")
    check_bounds(ref)
    require((ref["grammarSha256"] is None or is_digest(ref["grammarSha256"])) and isinstance(ref["stopSha256"], list)
            and all(is_digest(pin) for pin in ref["stopSha256"]), "Invalid tool-free request receipt.")
    reconstructable = ref["grammarSha256"] is None and not ref["stopSha256"]
    if reconstructable:
        request = {"prompt": case["query"], "grammarGbnf": None, "maxTokens": ref["maxTokens"],
                   "maxDuration": ref["maxDuration"], "stop": []}
        require(ref["requestSha256"] == digest(protocol.canonical(request)), "Frozen request and case query differ.")
    exact = False
    if finish == "stop":
        answer = result["response"].encode("utf-8")
        require(len(answer) == ref["responseUtf8Bytes"] and digest(answer) == ref["responseSha256"],
                "Stopped response differs from its native receipt.")
        exact = result["response"] == case["reference"]
    require(uint(ref["wallMs"]), "Invalid native process wall time.")
    # The source model size is measured once for the configuration.
    metrics = {k: v for k, v in measured["metrics"].items() if k != "modelBytes"}
    if include_wall:
        metrics["probeWallMs"] = ref["wallMs"]
    return {"finish": finish, "outcome": result["outcome"], "exact": exact, "metrics": metrics, "eventSeq": ref["eventSeq"],
            "engine": measured["runtime"], "exactBasis": "stopped-reply-text" if finish == "stop" else "no-normal-response",
            "requestFrame": {k: ref[k] for k in ("requestSha256", "maxTokens", "maxDuration", "grammarSha256", "stopSha256")},
            "frameCheck": "reconstructed-from-case" if reconstructable else "matching-receipt-fingerprints"}


def host_block(root, pack, pack_pin, names, expected=None):
    raw = read(root / "proof.json", protocol.MAX_BYTES)
    proof = protocol.document(raw)
    require(proof.get("format") == "trollm.host-replay.v1" and proof.get("casePackSha256") == pack_pin
            and len(set(names)) == 2 and set(proof["candidates"]) == set(names), "Replay proof or candidate selection differs.")
    observations = read(root / "observations.jsonl", protocol.MAX_BYTES)
    proof_sha, observation_sha = digest(raw), digest(observations)
    if expected is not None:
        require(tuple(expected) == (proof_sha, observation_sha), "The replay files differ from the supplied pins.")
    if "observationsSha256" in proof:
        require(proof["observationsSha256"] == observation_sha, "Observation bytes differ from their replay proof.")
    bound = expected is not None or "observationsSha256" in proof
    require(is_digest(proof.get("driverSha256")), "Replay driver digest is missing.")
    with tempfile.TemporaryDirectory(prefix="trollm-replay-observations-") as private:
        path = Path(private) / "observations.jsonl"
        path.write_bytes(observations)
        records = protocol.load_records(path, pack, pack_pin)
    source = proof["source"]
    require(isinstance(source, dict), "Invalid original input provenance.")
    source_key = HOST_SOURCE_KEYS.get(source.get("kind"))
    require(source_key is not None and set(HOST_SOURCE_KEYS.values()).intersection(source) == {source_key}
            and is_digest(source[source_key]) and is_digest(source["flowSha256"]),
            "Original input kind and digest fields disagree.")
    if source_key == "workerSelectionSha256":
        worker_sources.check_source(source, (case["id"] for case in pack["cases"]))
    elif source_key == "checkpointSha256":
        from replay import checkpoint

        checkpoint.check_source(source, (case["id"] for case in pack["cases"]), case_pack_sha=pack_pin, slot="reasoner")
    trials = {t["id"]: t for t in proof["trials"]}
    require(0 < len(trials) == len(proof["trials"]) <= 2 * MAX_CASES, "Duplicate or empty native trial list.")
    by_id = defaultdict(dict)
    sides = dict(zip(names, ("baseline", "candidate")))
    configurations, context = host_settings(proof["candidates"], sides)
    host = proof["host"]
    protocol.fields(host, ("system", "architecture", "logicalCpusInAffinity"))
    protocol.label(host["architecture"])
    require(host["system"] == "Linux" and uint(host["logicalCpusInAffinity"], 32) and host["logicalCpusInAffinity"] > 0
            and uint(proof["repeat"], 32) and proof["repeat"] > 0, "Invalid host or repeat identity.")
    association = "legacy-trial-ids"
    if "observationsSha256" in proof:
        association = "producer-digest"
    if expected is not None:
        association = "external-pair-pins"
    initial_verification = {side: proof["candidates"][name].get("weightVerifyMs") for name, side in sides.items()}
    require(all(v is None or uint(v) for v in initial_verification.values()), "Invalid initial model verification time.")
    block = Block({"kind": "native-host", "reportedHost": host, "method": "fresh native host process", "modelState": "cold",
                   "driverSha256": proof["driverSha256"], "individualHostIdentityVerified": False},
                  configurations, {"proofSha256": proof_sha, "observationsSha256": observation_sha, "association": association,
                                   source_key: source[source_key], "sourceBundleSha256": source["flowSha256"],
                                   "sourceKind": source["kind"], "repeat": proof["repeat"],
                                   "initialWeightVerifyMs": initial_verification}, list(trials))
    if source_key == "workerSelectionSha256":
        block.sources.update(workerLineageSha256=worker_sources.lineage_sha256(source),
                             originalArchivesRecheckedByAnalyzer=False)
    elif source_key == "checkpointSha256":
        block.sources.update(checkpointSourceSha256=digest(protocol.canonical(source)),
                             originalCheckpointRecheckedByAnalyzer=False)
    cases = {c["id"]: c for c in pack["cases"]}
    for row in records:
        t = row["trial"]
        require(t["id"] in trials and row["axis"] in ("semanticQuality", "deviceFitness")
                and row["axis"] not in by_id[t["id"]], "Missing or duplicated native trial evidence.")
        ref = trials[t["id"]]
        model = proof["candidates"][t["candidate"]]
        original = source["cases"][ref["caseId"]] if source_key == "workerSelectionSha256" else None
        event_source = original["segmentManifestSha256"] if original else source[source_key]
        checkpoint_pins = {}
        if source_key == "checkpointSha256":
            checkpoint_pins = checkpoint_trial_pins(source, ref["caseId"], ref["eventSeq"], ref["requestSha256"])
            require(all(ref.get(key) == pin for key, pin in checkpoint_pins.items()),
                    "Replay trial checkpoint pins differ from its proof.")
            event_source = checkpoint_pins["checkpointCaseSha256"]
        require(t["caseId"] == ref["caseId"] and t["candidate"] == ref["candidate"] and t["repeat"] == proof["repeat"]
                and t["flowSha256"] == source["flowSha256"] and row["source"]["kind"] == "host"
                and row["source"]["sha256"] == event_source and row["source"]["revision"] == model["runtimeRevision"]
                and all(t.get(k) == model[k] for k in ("settingsSha256", "modelSha256", "runtimeRevision"))
                and row["event"] == {"stream": "main", "seq": ref["eventSeq"]}
                and is_digest(ref["requestSha256"]), "Native trial identity differs from its proof.")
        keyed = {k: v for k, v in t.items() if k != "id"}
        if original:
            require(ref["eventSeq"] == original["eventSeq"] and ref["requestSha256"] == original["requestSha256"],
                    "Replay trial differs from its original Android worker evidence.")
            keyed.update(sourceManifestSha256=event_source, sourceEventSha256=original["eventSha256"])
        keyed.update({source_key: source[source_key], "eventSeq": ref["eventSeq"], "requestSha256": ref["requestSha256"]})
        keyed.update(checkpoint_pins)
        require(t["id"] == "replay-" + digest(protocol.canonical(keyed)), "Native request fingerprint differs.")
        by_id[t["id"]][row["axis"]] = row["data"]
    require(trials.keys() == by_id.keys(), "Replay proof and observations cover different trials.")
    for trial_id, ref in trials.items():
        name, case = ref["candidate"], ref["caseId"]
        sample = host_sample(ref, by_id[trial_id], proof["candidates"][name], context, cases[case], bound)
        block.trials[sides[name]][case].append(sample)
    return block


DEVICE_FIELDS = ("manufacturer", "model", "androidSdk", "socManufacturer", "socModel", "firmwareBuild", "abi",
                 "applicationId", "apkSha256", "revision")


def phone_sample(r, request, reference, metrics):
    finish = r["finishReason"] or "error"
    exact = False
    if r["trialOutcome"] == "response":
        answer = r["modelIo"]["response"]
        exact = android_trials.matches(reference, answer["utf8Bytes"], answer["sha256"])
    reported = r["diagnostics"].get("settings", {})
    require(isinstance(reported, dict), "Invalid Android execution settings.")
    settings = {k: reported.get(k) for k in (*THREAD_SETTINGS, "engine", "backend")}
    require(all(v is None or (uint(v, 32) and v > 0) for k, v in settings.items() if k in THREAD_SETTINGS)
            and settings["engine"] in (None, "llama.cpp", "bitnet-i2s") and settings["backend"] in (None, "cpu"),
            "Invalid Android execution settings.")
    prep = r["diagnostics"].get("preparationAsync")
    require(prep is None or type(prep) is bool, "Invalid model preparation observation.")
    frame = {"requestSha256": digest(protocol.canonical(request)), "maxTokens": request["maxTokens"],
             "maxDuration": request["maxDuration"], "grammarSha256": None, "stopSha256": []}
    trace_ids = {key: r["diagnostics"][key] for key in ("traceCallId", "tracePreparationId") if key in r["diagnostics"]}
    require(all(isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)
                for value in trace_ids.values()), "Invalid Android trace correlation ID.")
    return {**trace_ids, "finish": finish, "outcome": r["trialOutcome"], "exact": exact, "eventSeq": r["seq"],
            "metrics": metrics, "requestFrame": frame, "observedSettings": settings, "preparationAsync": prep,
            "exactBasis": "response-utf8-length-and-sha256" if r["trialOutcome"] == "response" else "no-normal-response",
            "frameCheck": "verified-candidate-receipt"}


def check_device_event(event, call):
    # Android projects these fields into numeric receipts; optional fields can
    # be missing in the journal and null in the receipt. Raw settings may also
    # include values that the producer does not report as an observed backend.
    def observations(item):
        diag, io = item.get("diagnostics") or {}, item.get("modelIo") or {}
        settings = diag.get("settings") or {}
        return ([item.get(key) for key in ("ms", "tokensIn", "tokensOut")] + [io.get("firstSampledTokenMs")]
                + [diag.get(key) for key in ("totalMs", "weightVerifyMs", "loadMs", "preparationWaitMs",
                                              "prepareMs", "prefillMs", "generationMs", "preparationAsync",
                                              "traceCallId", "tracePreparationId")]
                + [settings.get(key) for key in THREAD_SETTINGS]
                + [settings.get("engine") if settings.get("engine") in ("llama.cpp", "bitnet-i2s") else None,
                   settings.get("backend") if settings.get("backend") == "cpu" else None])
    require(protocol.canonical(observations(event)) == protocol.canonical(observations(call)),
            "Journal measurements or execution settings disagree with the worker receipt.")


def device_worker_coverage(doc, archived, requests):
    case_for_task = {task: case for case, (task, _) in requests.items()}
    task_pins = {digest(task.encode()) for task in case_for_task}
    calls = {call["seq"]: call for call in doc["modelCalls"]}
    require(len(calls) == len(doc["modelCalls"]), "Duplicate model call sequence in device checkpoint.")
    unlabelled = [call for call in calls.values() if call.get("caseId") is None]
    require(all(call.get("taskRefSha256") not in task_pins and call.get("nodeSha256") not in task_pins
                for call in unlabelled), "A model call for a handoff task lacks its case identity.")
    unconfigured = android_trials.unconfigured_worker_error(doc)
    require(not (unconfigured and archived.get("receipts")),
            "An unconfigured worker has archived model-call receipts.")
    outside = set()
    for row in archived.get("receipts", ()):
        receipt, seq = row["data"], row["seq"]
        if seq in calls:
            require(protocol.canonical(receipt) == protocol.canonical(calls[seq]),
                    "Archived numerical receipt differs from its worker checkpoint.")
        elif receipt.get("caseId") is not None or receipt.get("taskRefSha256") in task_pins:
            outside.add(seq)

    checkpoint_events = android_trials.journal_links(doc).values()
    archive_events = []
    for row in archived.get("main", ()):
        event = row["data"]
        if row["seq"] in calls:
            segments.check_event_receipt(event, calls[row["seq"]])
        if event.get("type") == "model_call":
            archive_events.append((row["originalSha256"], event))
    for pin, event in chain(checkpoint_events, archive_events):
        require(not unconfigured, "An unconfigured worker has model activity in its journal.")
        seq = event["seq"]
        if seq in calls:
            call = calls[seq]
            require(pin == call["eventSha256"] and case_for_task.get(event.get("taskRef")) == call.get("caseId"),
                    "Journal model call differs from the worker case identity.")
            check_device_event(event, call)
        elif event.get("taskRef") in case_for_task:
            outside.add(seq)
    return {"unlabelledModelCalls": len(unlabelled), "caseCallsOutsideCheckpoint": len(outside),
            "modelSlotRecorded": bool(doc["models"]),
            "caseReceiptsComplete": not (unlabelled or outside or doc["omittedReceipts"])}


def android_run(paths, handoff, platform, *, device_comparison=False):
    pack, pin, candidate_record, _ = handoff
    requests = dict(candidate.case_requests(pack, candidate_record))
    references = {case["id"]: case["reference"] for case in pack["cases"]}
    require(1 <= len(paths) <= 64, "Choose up to 32 worker checkpoints and their optional archive manifests.")
    snapshots, docs, manifests = [], [], {}
    remaining = android_trials.LIMIT
    with tempfile.TemporaryDirectory(prefix="trollm-phone-comparison-") as private:
        for index, path in enumerate(paths):
            raw = read(path, android_trials.LIMIT)
            doc, file_sha = protocol.document(raw), digest(raw)
            if doc.get("format") == segments.FORMAT:
                require(doc["workerId"] not in manifests and len(manifests) < 32, "Duplicate or excess worker manifests.")
                manifests[doc["workerId"]] = (path, file_sha)
                continue
            remaining -= len(raw)
            require(remaining >= 0 and len(snapshots) < 32, "Worker checkpoints exceed the phone input limit.")
            saved = Path(private) / str(index)
            saved.write_bytes(raw)
            snapshots.append(saved)
            docs.append((doc, file_sha))
        observations, coverage = android_trials.verified_observations(
            pack, pin, snapshots, "measured", 1, "device" if platform == "physical" else "fixture", candidate_record,
            allow_unconfigured_failure=device_comparison
        )
    measurements = {(r["source"]["sha256"], r["event"]["seq"]): r["data"]["metrics"]
                    for r in observations if r["axis"] == "deviceFitness" and "trial" in r}
    trials, workers = defaultdict(list), []
    profile = None
    for doc, checkpoint_sha in docs:
        device = {key: doc["device"][key] for key in DEVICE_FIELDS}
        require(device["applicationId"] in protocol.DIAGNOSTIC_APPLICATIONS and uint(device["androidSdk"], 32)
                and device["androidSdk"] >= 33 and is_digest(device["apkSha256"])
                and len(device["revision"]) == 40 and all(c in "0123456789abcdef" for c in device["revision"])
                and all(isinstance(device[k], str) and 0 < len(device[k]) <= 512
                                                     for k in DEVICE_FIELDS if k != "androidSdk"),
                "Incomplete Android device or build identity.")
        require(doc["level"] in ("content", "receipts") and type(doc["resumedWorker"]) is bool
                and doc["workerState"] in ("running", "paused", "interrupted", "succeeded", "failed", "cancelled", "worker-error")
                and uint(doc["workerElapsedMs"]), "Invalid worker measurement scope.")
        require(profile is None or profile == device, "The Android device profile changed across workers.")
        profile = device
        pss = [row["processPssKiB"] * 1024 for row in doc["deviceSamples"] if row.get("processPssKiB") is not None]
        thermal = Counter(row["thermalStatus"] for row in doc["deviceSamples"] if row.get("thermalStatus") is not None)
        manifest, archived = {}, {}
        manifest_path, manifest_pin = manifests.pop(doc["workerId"], (None, None))
        if manifest_path is not None:
            manifest, archived, _ = segments.read_verified_archive(manifest_path, manifest_sha256=manifest_pin)
            archive_before_setup = (device_comparison and android_trials.unconfigured_worker_error(doc)
                                    and manifest["casePackSha256"] is None and not archived["receipts"]
                                    and not manifest["streams"]["receipts"]["omitted"])
            require(all(manifest[key] == doc[key] for key in ("workerId", "runId", "installationSha256", "flowSha256",
                                                              "level", "models"))
                    and (manifest["casePackSha256"] == doc["casePackSha256"] or archive_before_setup),
                    "Segment manifest belongs to a different worker or model configuration.")
        workers.append({"checkpointSha256": checkpoint_sha, "captureLevel": doc["level"], "workerState": doc["workerState"],
                        "archiveBudget": manifest.get("budget"), "segmentManifestSha256": manifest_pin,
                        "resumedWorker": doc["resumedWorker"], "elapsedMs": doc["workerElapsedMs"],
                        "sampledPeakPssBytes": max(pss, default=None), "pssSamples": len(pss),
                        "thermalStatusSamples": dict(thermal), "omittedSamples": doc["omittedDeviceSamples"],
                        "omittedReceipts": doc["omittedReceipts"], "omittedContentCalls": doc["omittedContentCalls"]})
        worker_hardware = hardware_profile.checked_profile(doc)
        if worker_hardware is not None:
            workers[-1]["hardwareProfile"] = worker_hardware
            series = hardware_profile.sensor_series(doc["deviceSamples"])
            if series:
                workers[-1]["sensorReadings"] = series
        if device_comparison:
            workers[-1].update(device_worker_coverage(doc, archived, requests))
        for r in doc["modelCalls"]:
            case = r.get("caseId")
            if case is None:
                continue
            sample = phone_sample(r, requests[case][1], references[case], measurements[(checkpoint_sha, r["seq"])])
            trials[case].append(sample)
    require(not manifests, "A supplied archive has no matching worker checkpoint.")
    return {"trials": trials, "workers": workers, "runPin": digest(docs[0][0]["runId"].encode()),
            "profile": profile,
            "workerAndCaseOrigins": [("worker", doc["workerId"]) for doc, _ in docs] +
                                    [("event", call["eventSha256"]) for doc, _ in docs
                                     for call in doc["modelCalls"] if call.get("caseId") is not None],
            "requestChecks": coverage["coverage"].get("candidateRequestBoundsChecked", 0)}


def android_profile_pair(left, right, platform, vary):
    summaries = []
    for device in (left, right):
        sdk_emulator = (device["model"].lower().startswith("sdk_gphone")
                        and device["socModel"].lower() in ("ranchu", "goldfish"))
        require(platform != "physical" or not sdk_emulator, "Reported SDK emulator conflicts with the physical declaration.")
        summaries.append({"reportedDeviceProfileSha256": digest(protocol.canonical(device)),
                          "deviceSignature": "sdk-emulator" if sdk_emulator else "unclassified",
                          "abi": device["abi"], "androidSdk": device["androidSdk"]})
    if vary != "device":
        require(left == right, "Device, firmware, APK or runtime differs between the two Android runs.")
        return {**summaries[0], "apkSha256": left["apkSha256"]}

    require(all(left[key] == right[key] for key in ("applicationId", "apkSha256", "revision")),
            "Device comparisons require the same diagnostic APK and source revision.")
    hardware_keys = ("manufacturer", "model", "socManufacturer", "socModel")
    unknown = {"", "unknown", "n/a", "unspecified"}

    def known_difference(key):
        pair = {device[key].strip().casefold() for device in (left, right)}
        return len(pair) == 2 and pair.isdisjoint(unknown)

    require(any(known_difference(key) for key in hardware_keys),
            "Device comparisons require a difference in the reported handset or SoC identity.")
    for summary, device in zip(summaries, (left, right)):
        require(all(device[key].isprintable() for key in (*hardware_keys, "abi")),
                "Invalid Android hardware label.")
        summary.update({key: device[key] for key in hardware_keys})
        summary["firmwareBuildSha256"] = digest(device["firmwareBuild"].encode())
    return {"apkSha256": left["apkSha256"], "revision": left["revision"],
            "deviceProfiles": dict(zip(("baseline", "candidate"), summaries))}


def android_worker_references(records):
    sources = [record["requestSource"] for record in records]
    if all(source["kind"] != worker_sources.SOURCE_KIND for source in sources):
        return {}
    require(all(source["kind"] == worker_sources.SOURCE_KIND for source in sources)
            and worker_sources.lineage_sha256(sources[0]) == worker_sources.lineage_sha256(sources[1]),
            "Android handoffs use different original worker events.")
    sides = {side: {"workerSelectionSha256": source["workerSelectionSha256"],
                    "canonicalHandoffSha256": digest(protocol.canonical(record))}
             for side, source, record in zip(("baseline", "candidate"), sources, records)}
    return {"workerLineageSha256": worker_sources.lineage_sha256(sources[0]),
            "retainedHandoffReferences": sides, "originalArchivesRecheckedByAnalyzer": False}


def android_blocks(base_dir, candidate_dir, base_runs, candidate_runs, platform, process_start, vary):
    require(vary in ("model", "capture", "device"), "Unknown Android comparison.")
    handoffs = [candidate.verified_handoff(directory) for directory in (base_dir, candidate_dir)]
    pack, pack_pin = handoffs[0][:2]
    require(handoffs[1][1] == pack_pin and len(base_runs) == len(candidate_runs) and 1 <= len(base_runs) <= 32,
            "Supply the same case pack and one run per candidate in every block.")
    records = [x[2] for x in handoffs]
    require(records[0].get("caseErrorPolicy") == records[1].get("caseErrorPolicy"),
            "Android evaluation case error policies differ.")
    original_workers = android_worker_references(records)
    require(dict(candidate.case_requests(pack, records[0])) == dict(candidate.case_requests(pack, records[1]))
            and all(records[0]["phoneModel"][k] == records[1]["phoneModel"][k] for k in ("ctx", "temperature", "topP")),
            "Android request bounds or sampling settings differ.")
    configurations = {side: {"modelSha256": record["phoneModel"]["sha256"], "engine": record["phoneModel"].get("engine", "llamaCpp"),
                             "installationSha256": record["installationSha256"], "entryFlowSha256": record["entryFlowSha256"],
                             "settingsSha256": record["settingsSha256"], "caseErrorPolicy": record.get("caseErrorPolicy", "stop"),
                             "sampling": {k: record["phoneModel"][k] for k in ("ctx", "temperature", "topP")}}
                      for side, record in zip(("baseline", "candidate"), records)}
    model_changed = configurations["baseline"]["modelSha256"] != configurations["candidate"]["modelSha256"]
    if vary == "model":
        require(model_changed, "Choose distinct model pins for a model comparison.")
    else:
        require(configurations["baseline"] == configurations["candidate"],
                "Capture and device comparisons require the same installed candidate.")
    blocks = []
    seen_origins = set()
    for base_paths, other_paths in zip(base_runs, candidate_runs):
        runs = [android_run(paths, handoff, platform, device_comparison=vary == "device")
                for paths, handoff in zip((base_paths, other_paths), handoffs)]
        profiles = android_profile_pair(runs[0]["profile"], runs[1]["profile"], platform, vary)
        if vary == "device":
            for run in runs:
                origins = run["workerAndCaseOrigins"]
                require(len(origins) == len(set(origins)) and seen_origins.isdisjoint(origins),
                        "Each device trial needs independent workers and original model-call receipts.")
                seen_origins.update(origins)
        policies = [{(w["captureLevel"], w["archiveBudget"]) for w in run["workers"]} for run in runs]
        require(all(len(policy) == 1 for policy in policies), "Each Android run needs one capture policy for comparison.")
        policy = [next(iter(values)) for values in policies]
        require((policy[0][1] is None) == (policy[1][1] is None), "Supply archive budget evidence for both runs or neither.")
        require((policy[0] == policy[1]) == (vary != "capture"), "Capture policies differ from the selected comparison.")
        run_pins = [run["runPin"] for run in runs]
        block = Block({"kind": "android", "operatorDeclaredPlatform": platform, "operatorDeclaredProcessStart": process_start,
                       "comparison": vary, "captureLevels": [level for level, _ in policy], "archiveBudgets": [budget for _, budget in policy],
                       "archiveBudgetVerified": policy[0][1] is not None, "individualDeviceIdentityVerified": False,
                       **profiles, "method": "native Android model-call receipt"},
                      configurations, dict(zip(("baselineRunIdSha256", "candidateRunIdSha256"), run_pins)), run_pins)
        block.sources.update(original_workers)
        for side, run in zip(("baseline", "candidate"), runs):
            block.trials[side] = run["trials"]
            block.workers[side] = {"intervals": run["workers"], "verifiedRequests": run["requestChecks"]}
            if vary == "device":
                final_state = run["workers"][-1]["workerState"]
                block.workers[side]["caseReceiptsComplete"] = (
                    not run["workers"][0]["resumedWorker"]
                    and final_state in ("succeeded", "failed", "cancelled", "worker-error")
                    and all(w["caseReceiptsComplete"] for w in run["workers"])
                )
        blocks.append(block)
    return pack, pack_pin, blocks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    host = sub.add_parser("host", help="Use completed native paired replay directories")
    host.add_argument("--pack", type=Path, required=True)
    host.add_argument("--compare", nargs=2, required=True, metavar=("BASELINE", "CANDIDATE"))
    host.add_argument("--run", type=Path, action="append", required=True)
    host.add_argument("--pins", nargs=2, action="append", metavar=("PROOF_SHA256", "OBSERVATIONS_SHA256"),
                      help="Externally retained byte pins, one pair per run, to bind wall time on legacy captures")
    phone = sub.add_parser("android", help="Use pinned candidate handoffs and Android checkpoints")
    for side in ("baseline", "candidate"):
        phone.add_argument(f"--{side}-handoff", type=Path, required=True)
        phone.add_argument(f"--{side}-run", type=Path, nargs="+", action="append", required=True,
                           help="One run’s chronological checkpoints and optional verified worker manifests; repeat for another block")
    phone.add_argument("--vary", choices=("model", "capture", "device"), default="model",
                       help="Compare model pins, capture policies, or the same installed workload on different hardware profiles")
    phone.add_argument("--platform", choices=("physical", "emulator", "fixture"), required=True)
    phone.add_argument("--process-start", choices=("unknown", "new-process", "retained-process"), default="unknown",
                       help="Operator-recorded process condition at the start of each run")
    for mode in (host, phone):
        mode.add_argument("--output", type=Path, help="New private JSON report")
    args = parser.parse_args()
    try:
        if args.mode == "host":
            pack, pin = protocol.load_pack(args.pack)
            require(1 <= len(args.run) <= 32, "Choose at most 32 native replay blocks.")
            pins = args.pins or [None] * len(args.run)
            require(len(pins) == len(args.run), "Expected one pair of file pins per replay.")
            blocks = [host_block(path, pack, pin, args.compare, expected) for path, expected in zip(args.run, pins)]
        else:
            pack, pin, blocks = android_blocks(args.baseline_handoff, args.candidate_handoff, args.baseline_run,
                                              args.candidate_run, args.platform, args.process_start, args.vary)
        result = summarize(pack, pin, blocks)
        if args.output is None:
            print(json.dumps(result, ensure_ascii=True, allow_nan=False, sort_keys=True))
        else:
            protocol.write_new_private(args.output, protocol.canonical(result) + b"\n")
    except EvidenceError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError, RecursionError):
        parser.exit(1, "Unable to check the selected paired evidence.\n")


if __name__ == "__main__":
    main()
