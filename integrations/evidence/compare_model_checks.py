#!/usr/bin/env python3
"""Compare two saved built-in Android model checks from the same physical device."""

import argparse
from pathlib import Path
import re
from uuid import UUID

if __package__:
    from . import hardware_profile, model_check, protocol
else:
    import hardware_profile
    import model_check
    import protocol

require = protocol.require
number = model_check.number
digest = model_check.digest

FORMAT = "trollm.android-model-check-comparison.v1"
DEVICE_FIELDS = ("manufacturer", "model", "socManufacturer", "socModel", "androidSdk", "firmwareBuild",
                 "abi", "applicationId", "apkSha256", "revision")
CONFIG_FIELDS = ("modelSha256", "engine", "contextTokens", "temperature", "topP")
NATIVE_NUMBERS = ("configuredThreads", "configuredBatchThreads", "batchTokens", "microBatchTokens")
NATIVE_FIELDS = ("engine", "backend", "configuredContextTokens", *NATIVE_NUMBERS)
TIMES = {"executorTotalMs": "totalMs", "prepareMs": "prepareMs", "prefillMs": "prefillMs",
         "decodeMs": "generationMs"}
NATIVE_PHASES = ("prepareMs", "prefillMs", "decodeMs")
LOAD_TIMES = ("weightVerifyMs", "loadMs", "preparationWaitMs")
METRICS = ("callMs", *TIMES, "firstSampledTokenMs", "tokensIn", "tokensOut")
SAMPLE_INTERVAL_MS = 1000
STATES = ("running", "paused", "interrupted", "succeeded", "failed", "cancelled", "worker-error")
NORMAL = ("exact", "different")
CASES = ("delivery", "fit")
TARGET = 3
SIDES = ("left", "right")


def read_checkpoint(path):
    with protocol.local_file(path, hardware_profile.MAX_BYTES) as stream:
        raw = stream.read(hardware_profile.MAX_BYTES + 1)
    require(len(raw) <= hardware_profile.MAX_BYTES, "Worker checkpoint exceeds its byte limit.")
    return protocol.document(raw), digest(raw)


def device_identity(doc):
    device = doc["device"]
    protocol.fields(device, DEVICE_FIELDS)
    tokens = ("manufacturer", "model", "socManufacturer", "socModel", "firmwareBuild", "abi")
    require(number(device["androidSdk"], 33, 2**32 - 1)
            and device["applicationId"] in protocol.DIAGNOSTIC_APPLICATIONS
            and model_check.is_digest(device["apkSha256"])
            and type(device["revision"]) is str and re.fullmatch("[a-f0-9]{40}", device["revision"])
            and all(type(device[key]) is str and 0 < len(device[key].encode("utf-8")) <= 512
                    and device[key].isprintable() and device[key].strip()
                    and device[key].strip().lower() != "unknown" for key in tokens),
            "Incomplete diagnostic APK, Android OS, SoC or firmware identity.")
    return {"profileSha256": digest(protocol.canonical(device)), "apkSha256": device["apkSha256"],
            "androidSdk": device["androidSdk"]}


def worker_scope(doc):
    for key in ("runId", "workerId"):
        value = doc.get(key)
        require(type(value) is str, "Invalid diagnostic run or worker identity.")
        try:
            uuid = UUID(value)
        except ValueError:
            raise protocol.EvidenceError("Invalid diagnostic run or worker identity.") from None
        require(str(uuid) == value and uuid.version == 4, "Invalid diagnostic run or worker identity.")
    require(doc["runId"] != doc["workerId"], "Run and worker identity must be distinct.")
    require(doc.get("workerState") in STATES and number(doc.get("workerElapsedMs"))
            and all(number(doc.get(key), 0, 0) for key in ("contentCalls", "omittedContentCalls")),
            "Invalid receipt-only worker scope.")
    require(doc["resumedWorker"] is False, "Use checkpoints from fresh runs. Resumed worker fragments cannot be compared.")


def conditions(doc):
    profile = hardware_profile.checked_profile(doc)
    rows = hardware_profile.samples(doc)
    offsets = [row["offsetMs"] for row in rows]
    thermal = sorted({row["thermalStatus"] for row in rows if row["thermalStatus"] is not None})
    thermal_count = sum(row["thermalStatus"] is not None for row in rows)
    sampling = doc["deviceSampling"]
    interval = sampling.get("nominalIntervalMs")
    omitted = doc.get("omittedDeviceSamples")
    require(number(interval, SAMPLE_INTERVAL_MS, SAMPLE_INTERVAL_MS) and number(omitted)
            and sampling.get("thermal") == "PowerManager.currentThermalStatus ordinal",
            "Invalid hardware sampling metadata.")
    # One cadence at the edges and up to two between samples allows for scheduling jitter.
    covers_worker = bool(len(set(offsets)) >= 2 and omitted == 0 and offsets[0] <= interval
                         and doc["workerElapsedMs"] - offsets[-1] <= interval
                         and all(right - left <= 2 * interval for left, right in zip(offsets, offsets[1:])))
    thermal_state = ("mixed" if len(thermal) > 1 else
                     "constant-at-samples" if covers_worker and thermal_count == len(rows) else "unknown")
    battery = (profile or {}).get("battery", {})
    power = {}
    for name in ("charging", "plugged"):
        entry = battery.get(name)
        state, first, last, observed, changed = "unknown", None, None, None, None
        if entry:
            first, last = entry["first"]["value"], entry["last"]["value"]
            observed, changed = entry.get("observedSamples"), entry.get("changedWhileObserved")
            if first != last or changed is True:
                state = "mixed"
            elif covers_worker and entry["first"]["offsetMs"] == offsets[0] and entry["last"]["offsetMs"] == offsets[-1]:
                state = ("constant-at-samples" if observed == profile["sampleCount"] == len(rows)
                         and changed is False else "matching-endpoints")
        power[name] = {"status": state, "first": first, "last": last,
                       "observedSamples": observed, "changedWhileObserved": changed}
    return {"nominalIntervalMs": interval, "retainedSamples": len(rows), "omittedSamples": omitted,
            "firstOffsetMs": offsets[0] if offsets else None, "lastOffsetMs": offsets[-1] if offsets else None,
            "coverage": "sampled-worker-window" if covers_worker else "incomplete",
            "thermal": {"status": thermal_state, "samplesWithReading": thermal_count, "observedOrdinals": thermal},
            **power}


def measured(call, elapsed):
    diag, info = call["diagnostics"], call["modelIo"]
    values = {"callMs": call.get("ms"), **{key: diag.get(source) for key, source in TIMES.items()},
              **{key: diag.get(key) for key in LOAD_TIMES}, "firstSampledTokenMs": info.get("firstSampledTokenMs"),
              "tokensIn": call.get("tokensIn"), "tokensOut": call.get("tokensOut")}
    require(all(values[key] is None or number(values[key], 0, elapsed)
                for key in (*TIMES, *LOAD_TIMES, "callMs", "firstSampledTokenMs")),
            "A model measurement exceeds its worker interval.")
    call_ms, total_ms = values["callMs"], values["executorTotalMs"]
    require(call_ms is None or total_ms is None or call_ms == total_ms,
            "Executor total differs from the model call time.")
    outer_ms = call_ms if call_ms is not None else total_ms
    phases = [values[key] for key in NATIVE_PHASES]
    first_ms = values["firstSampledTokenMs"]
    if outer_ms is not None:
        # GenerationTimer's phases are sequential. First sampling overlaps them, and
        # async verification/loading may occur outside the executor call entirely.
        require(sum(ms for ms in phases if ms is not None) <= outer_ms
                and all(values[key] is None or values[key] <= outer_ms
                        for key in ("firstSampledTokenMs", "preparationWaitMs")),
                "A nested model measurement exceeds its call interval.")
    if first_ms is not None and all(ms is not None for ms in phases):
        # Each of the three phase clocks truncates separately to integer milliseconds.
        require(sum(phases[:2]) <= first_ms <= sum(phases) + len(phases) - 1,
                "First sampled token is outside the recorded native generation phases.")
    return values


def distribution(rows, key):
    result = model_check.spread(rows, key)
    if result:
        result["range"] = result["max"] - result["min"]
    return result


def native_settings(call):
    native = call["diagnostics"]["settings"]
    result = {key: native.get(key) for key in NATIVE_FIELDS}
    for key in NATIVE_NUMBERS:
        bits = 31 if key in ("configuredThreads", "configuredBatchThreads") else 32
        require(result[key] is None or number(result[key], 1, 2**bits - 1),
                "Invalid recorded native configuration.")
    batch, micro_batch = result["batchTokens"], result["microBatchTokens"]
    require((batch is None or micro_batch is None or micro_batch <= batch)
            and (result["engine"] == "bitnet-i2s" or result["backend"] is None),
            "Invalid recorded native configuration.")
    return result


def summarize(doc, pin, checked):
    models, calls = doc["models"], {row["seq"]: row for row in doc["modelCalls"]}
    config = {key: models[0][key] for key in CONFIG_FIELDS} if models else None
    elapsed = doc["workerElapsedMs"]
    retained = {case: [] for case in CASES}
    case_outcomes = {case: dict.fromkeys(model_check.OUTCOMES, 0) for case in CASES}
    settings = []
    bounds = []
    initial = checked["trials"][0]
    initial_outcome = initial["outcome"]
    first_load = None
    for trial in checked["trials"]:
        call = calls.get(trial["receiptSeq"])
        outcome = trial["outcome"]
        if trial is not initial:
            case_outcomes[trial["case"]][outcome] += 1
        if call and trial["receiptSeq"] == checked["loadReceiptSeq"]:
            values = measured(call, elapsed)
            if outcome not in NORMAL:
                values = {key: values[key] for key in LOAD_TIMES}
            async_preparation = call["diagnostics"].get("preparationAsync")
            require(async_preparation is None or type(async_preparation) is bool, "Invalid model preparation mode.")
            first_load = {"trial": trial["taskRef"], "outcome": outcome, "preparationAsync": async_preparation,
                          "measurements": values}
        if trial["phase"] != "retained-model" or outcome not in NORMAL:
            continue
        retained[trial["case"]].append(measured(call, elapsed))
        setting = native_settings(call)
        if setting not in settings:
            settings.append(setting)
        io = call["modelIo"]
        duration = io["maxDuration"]
        bounds.append((io["maxTokens"], duration["secs"], duration["nanos"]))

    by_case = {case: {"expectedRetainedTrials": TARGET, "outcomes": case_outcomes[case],
                      "retainedNormalCalls": len(rows),
                      "measurements": {key: distribution(rows, key) for key in METRICS}}
               for case, rows in retained.items()}
    report = {"checkpointSha256": pin, "runIdSha256": digest(doc["runId"].encode("ascii")),
              "workerIdSha256": digest(doc["workerId"].encode("ascii")), "workerState": doc["workerState"],
              "workerElapsedMs": elapsed, "configuration": config, "verifiedModelSizeBytes": checked["modelSizeBytes"],
              "expectedTrials": len(checked["trials"]), "outcomes": checked["outcomes"],
              "initialOutcome": initial_outcome, "firstRecordedLoad": first_load, "retainedByCase": by_case,
              "retainedNativeSettings": settings, "conditions": conditions(doc)}
    return report, bounds


def preference(sides, bounds, differences, native_differences, deltas):
    reasons = []
    if any(side["workerState"] != "succeeded" for side in sides):
        reasons.append("At least one worker did not finish successfully.")
    if any(side["outcomes"]["exact"] != side["expectedTrials"] for side in sides):
        reasons.append("At least one worker lacks exact normal answers for all seven trials.")
    if any(row["retainedNormalCalls"] != TARGET or not row["measurements"]["callMs"]
           or row["measurements"]["callMs"]["n"] != TARGET
           for side in sides for row in side["retainedByCase"].values()):
        reasons.append("Each question needs three proven retained call times per worker.")
    settings = [side["retainedNativeSettings"] for side in sides]
    if any(len(rows) != 1 or rows[0]["backend"] != "cpu"
           or any(rows[0][key] is None for key in NATIVE_NUMBERS) for rows in settings):
        reasons.append("The retained calls lack consistent native thread, batch or CPU backend observations.")
    if any(key in native_differences for key in NATIVE_NUMBERS):
        reasons.append("Observed native thread or batch settings differ between workers.")
    if bounds[0] != bounds[1]:
        reasons.append("The retained request bounds differ.")
    if any(side["configuration"] is None for side in sides):
        reasons.append("A worker lacks its recorded configuration.")
    elif not differences:
        reasons.append("Both workers used the same recorded model configuration.")
    left, right = (side["conditions"] for side in sides)
    if (left["thermal"]["status"] != "constant-at-samples" or right["thermal"]["status"] != "constant-at-samples"
            or left["thermal"]["observedOrdinals"] != right["thermal"]["observedOrdinals"]):
        reasons.append("Thermal readings are unknown, mixed, or differ between workers.")
    for name in ("charging", "plugged"):
        if (left[name]["status"] != "constant-at-samples" or right[name]["status"] != "constant-at-samples"
                or left[name]["first"] != right[name]["first"]):
            reasons.append(f"Observed {name} state is unknown, mixed, or differs between workers.")
    if reasons:
        return {"kind": "no-preference", "reasons": reasons}
    if all(value > 0 for value in deltas.values()):
        candidate = "left"
    elif all(value < 0 for value in deltas.values()):
        candidate = "right"
    else:
        return {"kind": "no-preference", "reasons": ["Neither configuration had a lower median call time for both questions."]}
    return {"kind": "candidate-for-representative-retest", "side": candidate,
            "reasons": ["This configuration had a lower observed median retained call time for both exact-answer questions."]}


def compare(left, right, *, same_physical_device):
    require(same_physical_device is True, "Confirm both checkpoints are from the same physical Android device.")
    a, b = (read_checkpoint(path) for path in (left, right))
    docs, pins = zip(a, b)
    require(pins[0] != pins[1], "Supply two different checkpoint files.")
    checked = [model_check.checked(doc) for doc in docs]
    require(all(check is not None for check in checked), "Both checkpoints must be built-in model checks.")
    for doc in docs:
        worker_scope(doc)
    require(len({doc[key] for doc in docs for key in ("runId", "workerId")}) == 4,
            "The checkpoints must come from distinct runs and workers.")
    events = [{call["eventSha256"] for call in doc["modelCalls"]} for doc in docs]
    require(not events[0] & events[1], "The checkpoints reuse original model-call receipts.")
    devices = [device_identity(doc) for doc in docs]
    require(devices[0] == devices[1], "The diagnostic APK, Android OS, SoC or firmware profile differs.")
    sides, bounds = zip(*(summarize(doc, pin, check) for doc, pin, check in zip(docs, pins, checked)))
    changes = [key for key in CONFIG_FIELDS if (sides[0]["configuration"] or {}).get(key)
               != (sides[1]["configuration"] or {}).get(key)]
    left_settings, right_settings = (side["retainedNativeSettings"] for side in sides)
    native_changes = [key for key in NATIVE_FIELDS
                      if {row[key] for row in left_settings} != {row[key] for row in right_settings}]
    deltas = {}
    for case in CASES:
        stats = [side["retainedByCase"][case]["measurements"]["callMs"] for side in sides]
        deltas[case] = stats[1]["median"] - stats[0]["median"] if all(stats) else None
    workload = {key: checked[0][key] for key in ("archiveSha256", "referencesSha256", "limits")}
    workload.update(flowSha256=docs[0]["flowSha256"], installationSha256=docs[0]["installationSha256"])
    return {"format": FORMAT, "workload": workload, "device": devices[0], "samePhysicalDevice": "operator-asserted",
            **dict(zip(SIDES, sides)), "configurationDifferences": changes, "nativeSettingDifferences": native_changes,
            "rightMinusLeftMedianRetainedCallMs": deltas,
            "decision": preference(sides, bounds, changes, native_changes, deltas),
            "limitations": [
                "Checkpoint hashes identify local files. The Android profile and receipt projections do not authenticate device origin.",
                "This workload contains two fixed questions. Retest with tasks and settings representative of the intended work.",
                "Call latency includes the observed amount of token work. Compare input and output token counts alongside the timings.",
                "Executor total and call time record the same outer interval. Native first-sample time overlaps the prepare, prefill and decode phases.",
                "The checkpoints record configured sampling and observed native settings. They cannot establish fallback behavior or performance of unmeasured hardware.",
                "Thermal and power readings describe sampled points. Legacy charging and plug summaries give endpoints only.",
            ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path, help="First saved worker checkpoint")
    parser.add_argument("right", type=Path, help="Second saved worker checkpoint")
    parser.add_argument("--same-physical-device", action="store_true", required=True,
                        help="Attest that both runs used the same physical Android device")
    parser.add_argument("--output", type=Path, help="Write a new private report file")
    args = parser.parse_args()
    try:
        result = compare(args.left, args.right, same_physical_device=args.same_physical_device)
        raw = protocol.canonical(result) + b"\n"
        if args.output:
            protocol.write_new_private(args.output, raw)
        else:
            print(raw.decode("utf-8"), end="")
    except protocol.EvidenceError as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError):
        parser.exit(1, "Cannot compare these checkpoints or write a new report.\n")


if __name__ == "__main__":
    main()
