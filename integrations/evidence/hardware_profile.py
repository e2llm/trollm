#!/usr/bin/env python3
"""Inspect one local Android worker checkpoint without exporting prompts, replies, or credentials."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys
from uuid import UUID

if __package__:
    from . import model_check, protocol
else:
    import model_check
    import protocol
from run_evidence import is_digest, require, uint

FORMAT = "trollm.android-hardware-profile.v1"
CHECKPOINT = "trollm.android-diagnostic.v1"
MAX_BYTES = 16 * 1024 * 1024
MAX_CALLS = 128
MAX_SAMPLES = 300
SENSOR_METRICS = {
    "batteryTemperatureDeciC": "whole_battery_temperature_deci_c",
    "batteryVoltageMillivolts": "whole_battery_voltage_mv",
    "batteryCurrentMicroamperes": "whole_battery_current_ua",
    "thermalHeadroom": "android_thermal_headroom",
}
PHASES = ("totalMs", "weightVerifyMs", "loadMs", "preparationWaitMs", "prepareMs", "prefillMs", "generationMs")
INVENTORY_CHOICES = {
    "supportedAbis": {"arm64-v8a", "armeabi-v7a", "armeabi", "x86", "x86_64", "riscv64"},
    "cpuFeatures": {"neon", "fp16", "dotprod", "i8mm", "sve", "sve2"},
    "compiledRuntimes": {"llama-cpp", "bitnet-i2s", "stub"},
}


def samples(doc):
    elapsed = doc["workerElapsedMs"]
    require(uint(elapsed), "Invalid device sampling interval.")
    return checked_samples(doc["deviceSamples"], elapsed)


def checked_samples(rows, elapsed):
    require((elapsed is None or uint(elapsed)) and isinstance(rows, list) and len(rows) <= MAX_SAMPLES,
            "Invalid device sampling interval.")
    previous = 0
    for row in rows:
        protocol.fields(row, ("offsetMs", "processPssKiB", "thermalStatus"), ("sensors",))
        offset, pss, thermal = row["offsetMs"], row["processPssKiB"], row["thermalStatus"]
        require(uint(offset) and previous <= offset and (elapsed is None or offset <= elapsed) and (pss is None or uint(pss, 32))
                and (thermal is None or (uint(thermal) and thermal <= 6)), "Invalid Android device sample.")
        if "sensors" in row:
            readings = row["sensors"]
            protocol.fields(readings, (), SENSOR_METRICS)
            require(bool(readings), "Empty Android sensor reading.")
            for key, value in readings.items():
                if key == "thermalHeadroom":
                    valid = type(value) in (float, int) and 0 <= value <= 3.4028235e38
                elif key == "batteryVoltageMillivolts":
                    valid = uint(value, 32) and value > 0
                else:
                    valid = type(value) is int and -(2**31) < value < 2**31
                require(valid, "Invalid Android sensor reading.")
        previous = offset
    return rows


def sensor_series(rows):
    return [{"offsetMs": row["offsetMs"], **row["sensors"]} for row in rows if "sensors" in row]


def checked_profile(doc):
    """Verify an optional summary against its own worker's retained sample window."""
    if "hardwareProfile" not in doc:
        return None
    require(doc.get("format") == CHECKPOINT, "Hardware observations need an Android checkpoint.")
    return profile_for_samples(doc["hardwareProfile"], samples(doc))


def profile_for_samples(profile, rows):
    protocol.fields(profile, ("format", "sampleCount", "firstOffsetMs", "lastOffsetMs"),
                    ("processCpuTimeMs", "processPeakRssKiB", "systemMemory", "thermalStatus", "battery", "inventory"))
    count, start, end = (profile[k] for k in ("sampleCount", "firstOffsetMs", "lastOffsetMs"))
    require(profile["format"] == FORMAT and uint(count) and 0 < count <= len(rows)
            and uint(start) and uint(end) and start <= end, "Invalid hardware observation coverage.")
    window = [row for row in rows if start <= row["offsetMs"] <= end]
    offsets = {row["offsetMs"] for row in window}
    require(count <= len(window) and {start, end} <= offsets and (count != 1 or start == end),
            "Hardware observation bounds differ from the retained worker samples.")
    if count == len(rows):
        require(start == rows[0]["offsetMs"] and end == rows[-1]["offsetMs"], "Hardware sampling interval differs.")
        require(("thermalStatus" in profile) == any(row["thermalStatus"] is not None for row in rows),
                "Observed thermal coverage differs from the retained samples.")
    used_offsets = {start, end}

    def point(item, valid):
        protocol.fields(item, ("offsetMs", "value"))
        require(uint(item["offsetMs"]) and item["offsetMs"] in offsets and valid(item["value"]),
                "Invalid hardware measurement or observation offset.")
        used_offsets.add(item["offsetMs"])
        return item["value"]

    def span(item, valid, optional=()):
        protocol.fields(item, ("first", "last"), optional)
        first, last = point(item["first"], valid), point(item["last"], valid)
        require(item["first"]["offsetMs"] <= item["last"]["offsetMs"]
                and (count != 1 or item["first"] == item["last"]), "Inconsistent hardware observation interval.")
        return first, last

    if "processCpuTimeMs" in profile:
        cpu = profile["processCpuTimeMs"]
        first, last = span(cpu, uint, ("deltaMs",))
        if "deltaMs" in cpu:
            require(uint(cpu["deltaMs"]) and last - first == cpu["deltaMs"]
                    and cpu["first"]["offsetMs"] < cpu["last"]["offsetMs"], "Invalid process CPU time delta.")
    if "processPeakRssKiB" in profile:
        point(profile["processPeakRssKiB"], uint)
    if "systemMemory" in profile:
        mem = profile["systemMemory"]
        protocol.fields(mem, (), ("totalBytes", "availableBytes", "minAvailableBytes", "lowMemoryObserved"))
        require(bool(mem) and ("availableBytes" in mem) == ("minAvailableBytes" in mem), "Invalid system memory summary.")
        if "totalBytes" in mem:
            span(mem["totalBytes"], lambda value: uint(value) and value > 0)
        if "availableBytes" in mem:
            first, last = span(mem["availableBytes"], uint)
            minimum = mem["minAvailableBytes"]
            require(point(minimum, uint) <= min(first, last) and
                    mem["availableBytes"]["first"]["offsetMs"] <= minimum["offsetMs"] <= mem["availableBytes"]["last"]["offsetMs"],
                    "Invalid minimum available system memory.")
        if "lowMemoryObserved" in mem:
            require(type(mem["lowMemoryObserved"]) is bool, "Invalid system memory pressure flag.")
    if "thermalStatus" in profile:
        thermal = profile["thermalStatus"]
        valid = lambda value: uint(value) and value <= 6
        first, last = span(thermal, valid, ("max",))
        require("max" in thermal and point(thermal["max"], valid) >= max(first, last)
                and thermal["first"]["offsetMs"] <= thermal["max"]["offsetMs"] <= thermal["last"]["offsetMs"],
                "Invalid observed thermal peak.")
        retained = [(r["offsetMs"], r["thermalStatus"]) for r in window if r["thermalStatus"] is not None]
        for key in ("first", "max", "last"):
            require((thermal[key]["offsetMs"], thermal[key]["value"]) in retained,
                    "Thermal observation differs from its retained Android sample.")
        if count == len(rows):
            require(retained[0] == (thermal["first"]["offsetMs"], first)
                    and retained[-1] == (thermal["last"]["offsetMs"], last)
                    and max(t for _, t in retained) == thermal["max"]["value"], "Thermal summary differs from samples.")
    if "battery" in profile:
        battery = profile["battery"]
        validators = {
            "chargeCounterMicroampereHours": lambda v: type(v) is int and -(2**31) < v < 2**31,
            "energyCounterNanowattHours": lambda v: type(v) is int and -(2**63) < v < 2**63,
            "charging": lambda v: type(v) is bool, "plugged": lambda v: type(v) is bool,
        }
        protocol.fields(battery, (), validators)
        require(bool(battery), "Empty battery observations.")
        for key, val in battery.items():
            if key not in ("charging", "plugged"):
                span(val, validators[key])
                continue
            first, last = span(val, validators[key], ("observedSamples", "changedWhileObserved"))
            require(("observedSamples" in val) == ("changedWhileObserved" in val),
                    "Incomplete power state observation coverage.")
            if "observedSamples" in val:
                n, changed = val["observedSamples"], val["changedWhileObserved"]
                low, high = val["first"]["offsetMs"], val["last"]["offsetMs"]
                possible = sum(low <= row["offsetMs"] <= high for row in window)
                require(uint(n) and 0 < n <= min(count, possible) and type(changed) is bool
                        and (n > 1 or val["first"] == val["last"]) and (changed or first == last)
                        and (not changed or n >= (3 if first == last else 2)),
                        "Power state observations contradict their sample count or endpoints.")
    if "inventory" in profile:
        inventory = profile["inventory"]
        graphics = ("advertisedGlesVersion", "advertisedVulkanVersion")
        protocol.fields(inventory, (), (*INVENTORY_CHOICES, *graphics))
        for key, values in INVENTORY_CHOICES.items():
            if key in inventory:
                items = inventory[key]
                require(isinstance(items, list) and 0 < len(items) <= len(values)
                        and all(type(v) is str and v in values for v in items) and len(set(items)) == len(items),
                        "Invalid advertised hardware inventory.")
        for key in graphics:
            if key in inventory:
                require(uint(inventory[key], 32) and inventory[key] > 0, "Invalid advertised graphics API version.")
    require(len(used_offsets) <= count, "Hardware measurements exceed the stated sample coverage.")
    return profile


def mlflow_metrics(doc):
    """Numbers from this worker only. MLflow stores doubles, so keep exact integers."""
    h = checked_profile(doc)
    if h is None:
        return {}
    values = {"hardware_sample_count": h["sampleCount"], "hardware_first_offset_ms": h["firstOffsetMs"],
              "hardware_last_offset_ms": h["lastOffsetMs"]}

    def add_point(prefix, reading):
        if abs(reading["value"]) <= 2**53 and reading["offsetMs"] <= 2**53:
            values[prefix] = int(reading["value"]) if type(reading["value"]) is bool else reading["value"]
            values[prefix + "_offset_ms"] = reading["offsetMs"]

    def add_span(prefix, reading):
        for side in ("first", "last"):
            add_point(prefix + "_" + side, reading[side])

    if "processCpuTimeMs" in h:
        cpu = h["processCpuTimeMs"]
        add_span("app_process_cpu_ms", cpu)
        if "deltaMs" in cpu:
            values["app_process_cpu_ms_observed_delta"] = cpu["deltaMs"]
    if "processPeakRssKiB" in h:
        add_point("app_process_lifetime_peak_rss_kib", h["processPeakRssKiB"])
    mem = h.get("systemMemory", {})
    for key, name in (("totalBytes", "system_total_bytes"), ("availableBytes", "system_available_bytes")):
        if key in mem:
            add_span(name, mem[key])
    if "minAvailableBytes" in mem:
        add_point("system_min_sampled_available_bytes", mem["minAvailableBytes"])
    if "lowMemoryObserved" in mem:
        values["system_low_memory_observed"] = int(mem["lowMemoryObserved"])
    if "thermalStatus" in h:
        add_span("android_thermal_status", h["thermalStatus"])
        add_point("android_thermal_status_observed_max", h["thermalStatus"]["max"])
    series = sensor_series(doc["deviceSamples"])  # checked_profile validated these rows.
    for key, name in SENSOR_METRICS.items():
        readings = [row for row in series if key in row]
        if readings:
            values[name + "_samples"] = len(readings)
            for suffix, choose in (("_min", min), ("_max", max)):
                observed = choose(readings, key=lambda row: row[key])
                add_point(name + suffix, {"offsetMs": observed["offsetMs"], "value": observed[key]})
    for key, name in (("chargeCounterMicroampereHours", "charge_uah"), ("energyCounterNanowattHours", "remaining_nwh"),
                      ("charging", "charging"), ("plugged", "plugged")):
        if key in h.get("battery", {}):
            reading = h["battery"][key]
            prefix = "whole_battery_" + name
            add_span(prefix, reading)
            if "observedSamples" in reading:
                values[prefix + "_observed_samples"] = reading["observedSamples"]
                values[prefix + "_changed_while_observed"] = int(reading["changedWhileObserved"])
    return {key: value for key, value in values.items() if abs(value) <= 2**53}


def distribution(values):
    """Nearest-rank median and p90, consistent with the paired measurements tool."""
    if not values:
        return None
    ordered = sorted(values)
    n = len(ordered)
    return {"count": n, "min": ordered[0], "p50": ordered[(n - 1) // 2],
            "p90": ordered[(n * 90 + 99) // 100 - 1], "max": ordered[-1]}


def model_summary(doc):
    models = doc["models"]
    calls = doc["modelCalls"]
    require(isinstance(models, list) and len(models) <= 128 and isinstance(calls, list) and len(calls) <= MAX_CALLS,
            "Invalid model inventory or receipt count.")
    groups = {}
    for model in models:
        slot = model["slotSha256"]
        require(is_digest(slot) and slot not in groups and is_digest(model["modelSha256"])
                and model["engine"] in ("llamaCpp", "bitnet") and uint(model["contextTokens"], 32) and model["contextTokens"] > 0
                and type(model["temperature"]) in (float, int) and 0 <= model["temperature"] <= 2
                and type(model["topP"]) in (float, int) and 0 < model["topP"] <= 1,
                "Invalid model configuration.")
        groups[slot] = {"slotSha256": slot, "modelSha256": model["modelSha256"], "configuredEngine": model["engine"],
                        "configuredContextTokens": model["contextTokens"], "configuredTemperature": model["temperature"],
                        "configuredTopP": model["topP"]}
    series = defaultdict(lambda: defaultdict(list))
    finishes, engines, backends = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    prev = 0
    for call in calls:
        seq = call["seq"]
        require(uint(seq) and seq > prev and is_digest(call["eventSha256"]), "Invalid or unordered model receipt.")
        prev = seq
        slot = call["slotSha256"]
        require(is_digest(slot), "Invalid model slot fingerprint.")
        groups.setdefault(slot, {"slotSha256": slot, "modelSha256": None, "configuredEngine": None,
                                "configuredContextTokens": None, "configuredTemperature": None, "configuredTopP": None})
        fail, finish = call.get("failed"), call.get("finishReason")
        require((fail is None or type(fail) is bool) and finish in (None, "stop", "length", "timeout", "grammar-reject")
                and (fail is not True or finish is None), "Invalid model finish.")
        finishes[slot][finish or ("native-error" if fail is True else "unreported")] += 1
        diag, io = call["diagnostics"], call["modelIo"]
        require(isinstance(diag, dict) and isinstance(io, dict), "Invalid native diagnostics.")
        config = diag.get("settings") or {}
        require(isinstance(config, dict) and config.get("engine") in (None, "llama.cpp", "bitnet-i2s")
                and config.get("backend") in (None, "cpu"), "Unrecognized Android engine observation.")
        engines[slot][config.get("engine") or "unreported"] += 1
        backends[slot][config.get("backend") or "unreported"] += 1
        groups_of_metrics = ((call, ("ms", "tokensIn", "tokensOut")), (diag, PHASES), (io, ("firstSampledTokenMs",)))
        for source, names in groups_of_metrics:
            for name in names:
                if source.get(name) is not None:
                    require(uint(source[name]), "Invalid model measurement.")
                    series[slot]["executorCallMs" if name == "ms" else name].append(source[name])
    for slot, row in groups.items():
        row.update(finishCounts=dict(finishes[slot]), attempted=sum(finishes[slot].values()),
                   reportedEngineCounts=dict(engines[slot]), reportedBackendCounts=dict(backends[slot]),
                   measurements={k: distribution(v) for k, v in series[slot].items()})
    return list(groups.values())


def inspect(doc, pin):
    require(doc.get("format") == CHECKPOINT and doc.get("nativeRuntime") == "trollm-uniffi"
            and doc.get("level") in ("receipts", "content") and is_digest(doc.get("flowSha256")) and is_digest(pin),
            "Select an Android diagnostic worker checkpoint.")
    for key in ("runId", "workerId"):
        require(str(UUID(doc[key])) == doc[key], "Invalid diagnostic worker identity.")
    require(type(doc["resumedWorker"]) is bool and isinstance(doc["workerState"], str)
            and doc["workerState"] in ("running","paused","interrupted","succeeded","failed","cancelled","worker-error"),
            "Invalid worker lifecycle state.")
    for key in ("omittedReceipts", "omittedDeviceSamples"):
        require(uint(doc.get(key)), "Missing diagnostic omission count.")
    device = doc["device"]
    device_fields = ("manufacturer", "model", "socManufacturer", "socModel", "abi")
    require(device.get("applicationId") in protocol.DIAGNOSTIC_APPLICATIONS and is_digest(device.get("apkSha256"))
            and uint(device.get("androidSdk"),32) and device["androidSdk"] >= 33
            and all(type(device.get(k)) is str and len(device[k].encode()) <= 256 and
                    (not device[k] or device[k].isprintable()) for k in device_fields), "Invalid diagnostic device.")
    observed = samples(doc)
    thermal = [x for x in observed if x["thermalStatus"] is not None]
    pss = [x["processPssKiB"] for x in observed if x["processPssKiB"] is not None]
    report = {"format": "trollm.worker-fitness-report.v1", "checkpointSha256": pin, "flowSha256": doc["flowSha256"],
              "runIdSha256": hashlib.sha256(doc["runId"].encode()).hexdigest(),
              "workerIdSha256": hashlib.sha256(doc["workerId"].encode()).hexdigest(),
              "device": {k: device[k] for k in (*device_fields,"androidSdk","apkSha256")},
              "workerState": doc["workerState"], "resumedWorker": doc["resumedWorker"],
              "workerElapsedMs": doc["workerElapsedMs"], "captureLevel": doc["level"],
              "omittedModelReceipts": doc["omittedReceipts"], "models": model_summary(doc),
              "sampling": {"retained":len(observed), "omitted": doc["omittedDeviceSamples"],
                           "firstOffsetMs": observed[0]["offsetMs"] if observed else None,
                           "lastOffsetMs": observed[-1]["offsetMs"] if observed else None,
                           "sampledProcessPssKiB": distribution(pss),
                           "observedThermalFirstMaxLast": [thermal[0]["thermalStatus"], max(r["thermalStatus"] for r in thermal),
                                                           thermal[-1]["thermalStatus"]] if thermal else None},
              "hardwareProfile": checked_profile(doc)}
    series = sensor_series(observed)
    if series:
        report["sampling"]["sensorReadings"] = series
    if "installationSha256" in doc:
        require(is_digest(doc["installationSha256"]), "Invalid installed bundle digest.")
        report["installationSha256"] = doc["installationSha256"]
    verified_check = model_check.checked(doc)
    if verified_check is not None:
        report["modelCheck"] = verified_check
        # File metadata was observed on the phone; the original GGUF need not accompany a checkpoint.
        report["deviceReportedModelFileBytes"] = doc["modelCheck"].get("modelSizeBytes")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--output", type=Path, help="Write a new private report file")
    args = parser.parse_args()
    try:
        with protocol.local_file(args.checkpoint, MAX_BYTES) as f:
            raw = f.read(MAX_BYTES + 1)
        require(len(raw) <= MAX_BYTES, "Worker checkpoint exceeds its byte limit.")
        result = inspect(protocol.document(raw), hashlib.sha256(raw).hexdigest())
        if args.output:
            protocol.write_new_private(args.output, protocol.canonical(result) + b"\n")
        else:
            print(json.dumps(result, ensure_ascii=True, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RecursionError):
        parser.exit(1, "Cannot read a valid Android checkpoint or write a new report.\n")


if __name__ == "__main__":
    main()
