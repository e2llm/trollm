"""Project verified frozen replay sessions into bounded numerical MLflow archives."""

import hashlib

if __package__:
    from . import protocol
    from .model_check import BITNET_DIGEST
else:
    import protocol
    from model_check import BITNET_DIGEST

FORMAT = "trollm.frozen-session-metrics.v1"
MAX_BYTES = 64 * 1024
MAX_CASES = 16
MAX_SAMPLES = 300
MAX_INTEGER = 2**53 - 1  # MLflow stores measurements as doubles.
HASHES = (
    "sessionIdSha256",
    "reportSha256",
    "packSha256",
    "casePackSha256",
    "sourceSha256",
    "modelSha256",
    "buildSha256",
    "deviceProfileSha256",
    "settingsSha256",
    "classifierSha256",
)
CASE_HASHES = ("caseIdSha256", "sourceLinkSha256", "requestSha256")
FAILURES = (
    "weight_verification_failed",
    "load_error",
    "preparation_timeout",
    "model_file_changed",
    "worker_failed",
    "receipt_write_failed",
)
STATES = ("succeeded", "failed", "cancelled", "interrupted")
CALLS = ("stop", "length", "timeout", "grammar_reject", "generate_error")
NON_CALLS = ("unsupported", "submission-unconfirmed", "missing")
PHASES = ("prepareMs", "prefillMs", "generationMs")
CALL_METRICS = {
    "executorCallMs": "executor_call_ms",
    "firstSampledTokenMs": "first_sampled_token_ms",
    "prepareMs": "prepare_ms",
    "prefillMs": "prefill_ms",
    "generationMs": "generation_ms",
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
}
PREPARATION = {"weightVerifyMs": "weight_verify_ms", "loadMs": "load_ms"}
SENSORS = (
    (
        "batteryTemperatureDeciC",
        "batteryTemperatureSamples",
        "batteryTemperatureMinDeciC",
        "batteryTemperatureMaxDeciC",
    ),
    ("batteryVoltageMillivolts", "batteryVoltageSamples", "batteryVoltageMinMv", "batteryVoltageMaxMv"),
    ("batteryCurrentMicroamperes", "batteryCurrentSamples", "batteryCurrentMinUa", "batteryCurrentMaxUa"),
)
BATTERY_STATES = ("charging", "plugged")
BATTERY_COUNTERS = (
    ("chargeCounterMicroampereHours", "batteryChargeCounter", "Uah", 2**31 - 1),
    ("energyCounterNanowattHours", "batteryEnergyCounter", "Nwh", MAX_INTEGER),
)
HARDWARE_FIELDS = {
    "sampleCount": "sample_count",
    "omittedSampleCount": "omitted_sample_count",
    "firstOffsetMs": "first_offset_ms",
    "lastOffsetMs": "last_offset_ms",
    "profileSampleCount": "profile_sample_count",
    "profileFirstOffsetMs": "profile_first_offset_ms",
    "profileLastOffsetMs": "profile_last_offset_ms",
    "processCpuDeltaMs": "process_cpu_observed_delta_ms",
    "processCpuFirstOffsetMs": "process_cpu_first_offset_ms",
    "processCpuLastOffsetMs": "process_cpu_last_offset_ms",
    "processPeakRssKiB": "process_lifetime_peak_rss_kib",
    "processPssSamples": "process_pss_samples",
    "sampledProcessPeakPssKiB": "process_sampled_peak_pss_kib",
    "systemTotalBytes": "system_last_total_bytes",
    "systemMinAvailableBytes": "system_min_sampled_available_bytes",
    "systemLowMemoryObserved": "system_low_memory_observed",
    "thermalStatusSamples": "thermal_status_samples",
    "thermalStatusMax": "thermal_status_observed_max",
    "thermalHeadroomSamples": "thermal_headroom_samples",
    "thermalHeadroomMin": "thermal_headroom_min",
    "thermalHeadroomMax": "thermal_headroom_max",
    "batteryTemperatureSamples": "whole_battery_temperature_samples",
    "batteryTemperatureMinDeciC": "whole_battery_temperature_min_deci_c",
    "batteryTemperatureMaxDeciC": "whole_battery_temperature_max_deci_c",
    "batteryVoltageSamples": "whole_battery_voltage_samples",
    "batteryVoltageMinMv": "whole_battery_voltage_min_mv",
    "batteryVoltageMaxMv": "whole_battery_voltage_max_mv",
    "batteryCurrentSamples": "whole_battery_current_samples",
    "batteryCurrentMinUa": "whole_battery_current_min_ua",
    "batteryCurrentMaxUa": "whole_battery_current_max_ua",
    "batteryChargingSamples": "whole_battery_charging_samples",
    "batteryPluggedSamples": "whole_battery_plugged_samples",
    "batteryChargeCounterEndpoints": "whole_battery_charge_counter_endpoints",
    "batteryEnergyCounterEndpoints": "whole_battery_energy_counter_endpoints",
    "batteryChargeCounterFirstUah": "whole_battery_charge_counter_first_uah",
    "batteryChargeCounterLastUah": "whole_battery_charge_counter_last_uah",
    "batteryChargeCounterFirstOffsetMs": "whole_battery_charge_counter_first_offset_ms",
    "batteryChargeCounterLastOffsetMs": "whole_battery_charge_counter_last_offset_ms",
    "batteryEnergyCounterFirstNwh": "whole_battery_remaining_energy_counter_first_nwh",
    "batteryEnergyCounterLastNwh": "whole_battery_remaining_energy_counter_last_nwh",
    "batteryEnergyCounterFirstOffsetMs": "whole_battery_remaining_energy_counter_first_offset_ms",
    "batteryEnergyCounterLastOffsetMs": "whole_battery_remaining_energy_counter_last_offset_ms",
    "batteryChargingFirst": "whole_battery_charging_first",
    "batteryChargingLast": "whole_battery_charging_last",
    "batteryPluggedFirst": "whole_battery_plugged_first",
    "batteryPluggedLast": "whole_battery_plugged_last",
}
COVERAGE = ("firstOffsetMs", "lastOffsetMs", "profileSampleCount", "profileFirstOffsetMs", "profileLastOffsetMs")
CPU = ("processCpuDeltaMs", "processCpuFirstOffsetMs", "processCpuLastOffsetMs")
require = protocol.require


def integer(value, low=0, high=MAX_INTEGER):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def present(obj, keys):
    count = sum(k in obj for k in keys)
    require(count in (0, len(keys)), "Incomplete frozen measurement group.")
    return count != 0


def validate_hardware(hardware, elapsed):
    protocol.fields(hardware, ("sampleCount", "omittedSampleCount"), HARDWARE_FIELDS)
    count, omitted = hardware["sampleCount"], hardware["omittedSampleCount"]
    require(
        integer(count, 0, MAX_SAMPLES) and integer(omitted) and (omitted == 0 or count == MAX_SAMPLES),
        "Invalid frozen hardware retention.",
    )
    if count == 0:
        require(len(hardware) == 2, "Empty sampling coverage cannot contain hardware observations.")
        return
    require(present(hardware, COVERAGE), "Missing hardware sample coverage.")
    first, last, n, profile_first, profile_last = (hardware[k] for k in COVERAGE)
    require(
        all(integer(v) for v in (first, last, profile_first, profile_last))
        and first <= profile_first <= profile_last <= last
        and (elapsed is None or last <= elapsed)
        and integer(n, 1, count)
        and (n != 1 or profile_first == profile_last)
        and (n != count or (first, last) == (profile_first, profile_last)),
        "Invalid frozen hardware sample window.",
    )
    if present(hardware, CPU):
        delta, start, end = (hardware[k] for k in CPU)
        require(
            n >= 2
            and integer(delta)
            and integer(start)
            and integer(end)
            and profile_first <= start < end <= profile_last,
            "Invalid worker CPU observation window.",
        )
    for key, low, high in (
        ("processPeakRssKiB", 0, MAX_INTEGER),
        ("systemTotalBytes", 1, MAX_INTEGER),
        ("systemMinAvailableBytes", 0, MAX_INTEGER),
        ("systemLowMemoryObserved", 0, 1),
    ):
        require(key not in hardware or integer(hardware[key], low, high), "Invalid frozen hardware observation.")
    if present(hardware, ("processPssSamples", "sampledProcessPeakPssKiB")):
        require(
            integer(hardware["processPssSamples"], 1, count)
            and integer(hardware["sampledProcessPeakPssKiB"], 0, 2**32 - 1),
            "Invalid sampled frozen process memory.",
        )
    for state in BATTERY_STATES:
        base = f"battery{state.title()}"
        points = (base + "First", base + "Last")
        samples = base + "Samples"
        if present(hardware, points):
            require(
                all(integer(hardware[k], 0, 1) for k in points)
                and (
                    samples not in hardware
                    or integer(hardware[samples], 1, n)
                    and (hardware[samples] != 1 or hardware[points[0]] == hardware[points[1]])
                ),
                "Invalid frozen power state observation.",
            )
        else:
            require(samples not in hardware, "Power state coverage needs endpoints.")
    for _, base, unit, limit in BATTERY_COUNTERS:
        fields = (
            base + "Endpoints",
            base + "First" + unit,
            base + "Last" + unit,
            base + "FirstOffsetMs",
            base + "LastOffsetMs",
        )
        if present(hardware, fields):
            points, first, last, start, end = (hardware[k] for k in fields)
            require(
                integer(first, -limit, limit)
                and integer(last, -limit, limit)
                and integer(start, profile_first, profile_last)
                and integer(end, start, profile_last)
                and integer(points, 1, min(2, n))
                and points == 1 + int((start, first) != (end, last)),
                "Invalid frozen whole-battery counter endpoints.",
            )
    if present(hardware, ("thermalStatusSamples", "thermalStatusMax")):
        require(
            integer(hardware["thermalStatusSamples"], 1, count) and integer(hardware["thermalStatusMax"], 0, 6),
            "Invalid frozen thermal status observation.",
        )
    if present(hardware, ("thermalHeadroomSamples", "thermalHeadroomMin", "thermalHeadroomMax")):
        readings = (hardware["thermalHeadroomMin"], hardware["thermalHeadroomMax"])
        observed = hardware["thermalHeadroomSamples"]
        require(
            integer(observed, 1, count)
            and all(
                type(v) in (int, float) and 0 <= v <= 3.4028235e38 and (isinstance(v, float) or int(float(v)) == v)
                for v in readings
            )
            and readings[0] <= readings[1]
            and (observed != 1 or readings[0] == readings[1]),
            "Invalid frozen thermal headroom observation.",
        )
    for _, samples, minimum, maximum in SENSORS:
        if present(hardware, (samples, minimum, maximum)):
            low, high = (1, 2**32 - 1) if samples == "batteryVoltageSamples" else (1 - 2**31, 2**31 - 1)
            observed = hardware[samples]
            require(
                integer(observed, 1, count)
                and integer(hardware[minimum], low, high)
                and integer(hardware[maximum], hardware[minimum], high)
                and (observed != 1 or hardware[minimum] == hardware[maximum]),
                "Invalid frozen battery observation.",
            )


def validate_call(metrics, outcome, engine):
    protocol.fields(metrics, ("executorCallMs",), CALL_METRICS)
    wall = metrics["executorCallMs"]
    require(
        all(integer(v) for v in metrics.values())
        and sum(metrics.get(k, 0) for k in PHASES) <= wall
        and metrics.get("firstSampledTokenMs", 0) <= wall,
        "Invalid frozen call timing.",
    )
    token_keys = ("inputTokens", "outputTokens")
    if outcome == "generate_error":
        require(not any(k in metrics for k in token_keys), "Generation failure has no token totals.")
    else:
        limit = 4096 if engine == "bitnet" else 32768
        require(
            present(metrics, token_keys)
            and integer(metrics["inputTokens"], 1, limit - 1)
            and integer(metrics["outputTokens"], 0, min(2048, limit - metrics["inputTokens"]))
            and (metrics["outputTokens"] > 0 or "firstSampledTokenMs" not in metrics),
            "Invalid frozen call token totals.",
        )
    return wall


def validate(envelope):
    """Check that the complete archive is safe to admit or project."""
    protocol.fields(
        envelope,
        (
            "format",
            *HASHES,
            "executionPlatform",
            "engine",
            "state",
            "failure",
            "workerElapsedMs",
            "preparation",
            "hardware",
            "cases",
        ),
    )
    require(
        envelope["format"] == FORMAT
        and all(
            protocol.is_digest(envelope[key]) or (key == "classifierSha256" and envelope[key] is None)
            for key in HASHES
        ),
        "Invalid frozen metrics format or provenance pin.",
    )
    platform, engine, state, failure, elapsed = (
        envelope[k] for k in ("executionPlatform", "engine", "state", "failure", "workerElapsedMs")
    )
    require(
        platform in ("android", "linux") and engine in ("llamaCpp", "bitnet") and state in STATES,
        "Invalid frozen session origin or state.",
    )
    require(
        (engine == "bitnet") == (envelope["modelSha256"] == BITNET_DIGEST),
        "Frozen session engine differs from its pinned model.",
    )
    require(
        (state in ("succeeded", "cancelled") and failure is None)
        or (state == "failed" and failure in FAILURES)
        or (state == "interrupted" and failure == "worker_interrupted"),
        "Invalid frozen session failure.",
    )
    require(elapsed is None if state == "interrupted" else integer(elapsed), "Invalid frozen worker duration.")
    prep, hardware, cases = (envelope[k] for k in ("preparation", "hardware", "cases"))
    protocol.fields(prep, PREPARATION)
    verify, load = prep["weightVerifyMs"], prep["loadMs"]
    require(
        all(v is None or integer(v) for v in (verify, load)) and (load is None or verify is not None),
        "Invalid frozen preparation timings.",
    )
    if platform == "android":
        validate_hardware(hardware, elapsed)
    else:
        require(hardware is None, "Linux frozen replay has no Android worker sampling.")
    require(isinstance(cases, list) and 1 <= len(cases) <= MAX_CASES, "Invalid frozen case count.")

    total = (verify or 0) + (load or 0)
    called = tail = False
    ids, links = set(), set()
    for index, row in enumerate(cases, 1):
        protocol.fields(
            row, ("index", *CASE_HASHES, "observedSettingsSha256", "outcome", "assessment", "modelState", "metrics")
        )
        observed = row["observedSettingsSha256"]
        require(
            all(protocol.is_digest(row[k]) for k in CASE_HASHES)
            and (observed is None or protocol.is_digest(observed))
            and row["caseIdSha256"] not in ids
            and row["sourceLinkSha256"] not in links,
            "Invalid or repeated frozen case provenance.",
        )
        ids.add(row["caseIdSha256"])
        links.add(row["sourceLinkSha256"])
        outcome, assessment, model_state, metrics = (
            row[k] for k in ("outcome", "assessment", "modelState", "metrics")
        )
        require(
            integer(row["index"], index, index) and outcome in (*CALLS, *NON_CALLS),
            "Invalid or out-of-order frozen case index or outcome.",
        )
        require(not tail or outcome == "missing", "Confirmed or pending cases must precede missing cases.")
        if outcome != "missing":
            require(
                verify is not None
                and failure not in ("load_error", "weight_verification_failed", "preparation_timeout"),
                "Frozen case coverage contradicts model verification.",
            )
        if outcome in NON_CALLS:
            require(
                assessment == "unknown" and model_state is None and observed is None and metrics == {},
                "An unconfirmed or unsupported call cannot have a measurement or assessment.",
            )
            require(
                outcome != "unsupported" or engine == "bitnet", "Only BitNet reports unsupported frozen grammar."
            )
            if outcome != "unsupported":
                require(
                    state != "succeeded" and (outcome != "submission-unconfirmed" or load is not None),
                    "Invalid frozen submission stage.",
                )
                tail = True
            continue
        require(
            load is not None and model_state == ("reused-model" if called else "fresh-model"),
            "Frozen model use contradicts the preparation or preceding calls.",
        )
        if outcome == "stop":
            allowed = ("correct", "incorrect")
            if envelope["classifierSha256"] is not None:
                allowed += ("withheld", "invalid-reply")
            require(assessment in allowed, "Invalid assessment for stopped frozen call.")
        else:
            require(assessment == "failed", "A native call failure must have a failed assessment.")
        called = True
        total += validate_call(metrics, outcome, engine)
    require(elapsed is None or total <= elapsed, "Measured frozen intervals exceed worker duration.")


def project_hardware(report):
    if report["executionPlatform"] == "linux":
        return None
    rows, profile = report["deviceSamples"], report["hardwareProfile"]
    hardware = {"sampleCount": len(rows), "omittedSampleCount": report["omittedDeviceSamples"]}
    if not rows:
        return hardware
    hardware.update(
        firstOffsetMs=rows[0]["offsetMs"],
        lastOffsetMs=rows[-1]["offsetMs"],
        profileSampleCount=profile["sampleCount"],
        profileFirstOffsetMs=profile["firstOffsetMs"],
        profileLastOffsetMs=profile["lastOffsetMs"],
    )
    cpu = profile.get("processCpuTimeMs", {})
    if "deltaMs" in cpu:
        hardware.update(
            processCpuDeltaMs=cpu["deltaMs"],
            processCpuFirstOffsetMs=cpu["first"]["offsetMs"],
            processCpuLastOffsetMs=cpu["last"]["offsetMs"],
        )
    if "processPeakRssKiB" in profile:
        hardware["processPeakRssKiB"] = profile["processPeakRssKiB"]["value"]
    pss = [row["processPssKiB"] for row in rows if row["processPssKiB"] is not None]
    if pss:
        hardware.update(processPssSamples=len(pss), sampledProcessPeakPssKiB=max(pss))
    memory = profile.get("systemMemory", {})
    if "totalBytes" in memory:
        hardware["systemTotalBytes"] = memory["totalBytes"]["last"]["value"]
    if "minAvailableBytes" in memory:
        hardware["systemMinAvailableBytes"] = memory["minAvailableBytes"]["value"]
    if "lowMemoryObserved" in memory:
        hardware["systemLowMemoryObserved"] = int(memory["lowMemoryObserved"])
    thermal = [row["thermalStatus"] for row in rows if row["thermalStatus"] is not None]
    if thermal:
        hardware.update(thermalStatusSamples=len(thermal), thermalStatusMax=max(thermal))
    headroom = [row["sensors"]["thermalHeadroom"] for row in rows if "thermalHeadroom" in row.get("sensors", {})]
    if headroom:
        hardware.update(
            thermalHeadroomSamples=len(headroom), thermalHeadroomMin=min(headroom), thermalHeadroomMax=max(headroom)
        )
    for sensor, samples, minimum, maximum in SENSORS:
        values = [row["sensors"][sensor] for row in rows if sensor in row.get("sensors", {})]
        if values:
            hardware.update({samples: len(values), minimum: min(values), maximum: max(values)})
    battery = profile.get("battery", {})
    for state in BATTERY_STATES:
        if state in battery:
            observed = battery[state]
            base = f"battery{state.title()}"
            hardware[base + "First"] = int(observed["first"]["value"])
            hardware[base + "Last"] = int(observed["last"]["value"])
            if "observedSamples" in observed:
                hardware[base + "Samples"] = observed["observedSamples"]
    for key, base, unit, _ in BATTERY_COUNTERS:
        if key in battery:
            first, last = battery[key]["first"], battery[key]["last"]
            hardware[base + "Endpoints"] = 1 + int(first != last)
            for side, point in (("First", first), ("Last", last)):
                hardware[base + side + unit] = point["value"]
                hardware[base + side + "OffsetMs"] = point["offsetMs"]
    return hardware


def build(report, pack, scored, *, settings_sha256, classifier_sha256):
    """Select values only after the native report and all of its scored cases have been verified."""
    cases = []
    for index, (row, item) in enumerate(zip(scored["cases"], pack["cases"], strict=True), 1):
        status = row["status"]
        if status in NON_CALLS:
            outcome, assessment = status, "unknown"
        else:
            outcome = row["finish"]
            if outcome != "stop":
                assessment = "failed"
            elif row["exact"] is None:
                assessment = "withheld"
            elif status == "invalid-reply":
                assessment = "invalid-reply"
            else:
                assessment = "correct" if row["exact"] else "incorrect"
        observed = row.get("observedSettings") or {}
        observed_pin = (
            hashlib.sha256(protocol.canonical(observed)).hexdigest()
            if any(v is not None for v in observed.values())
            else None
        )
        cases.append(
            {
                "index": index,
                "observedSettingsSha256": observed_pin,
                "caseIdSha256": hashlib.sha256(item["id"].encode("utf-8")).hexdigest(),
                "sourceLinkSha256": item["sourceLinkSha256"],
                "requestSha256": item["requestSha256"],
                "outcome": outcome,
                "assessment": assessment,
                "modelState": row.get("modelState"),
                "metrics": row.get("metrics", {}),
            }
        )
    envelope = {
        "format": FORMAT,
        "sessionIdSha256": hashlib.sha256(report["runId"].encode("ascii")).hexdigest(),
        **{
            k: report[k]
            for k in (
                "packSha256",
                "casePackSha256",
                "sourceSha256",
                "modelSha256",
                "executionPlatform",
                "engine",
                "state",
                "failure",
            )
        },
        "reportSha256": scored["reportSha256"],
        "buildSha256": scored["buildSha256"],
        "deviceProfileSha256": hashlib.sha256(protocol.canonical(report["device"])).hexdigest(),
        "settingsSha256": settings_sha256,
        "classifierSha256": classifier_sha256,
        "workerElapsedMs": report["elapsedMs"],
        "preparation": {k: report["preparation"][k] for k in PREPARATION},
        "hardware": project_hardware(report),
        "cases": cases,
    }
    validate(envelope)
    return envelope


def write_sessions(destination, envelopes):
    """Publish a newly created private directory containing one archive per selected session."""
    require(
        1 <= len(envelopes) <= 2
        and len({v["sessionIdSha256"] for v in envelopes}) == len(envelopes)
        and len({v["reportSha256"] for v in envelopes}) == len(envelopes),
        "Select one or two distinct frozen sessions.",
    )
    for envelope in envelopes:
        validate(envelope)
    raws = [protocol.canonical(envelope) + b"\n" for envelope in envelopes]
    require(all(len(raw) <= MAX_BYTES for raw in raws), "Frozen metrics archive exceeds its size limit.")
    files = {f"session-{index}.json": raw for index, raw in enumerate(raws, 1)}
    protocol.write_new_private_directory(destination, files)
    return [{"file": name, "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in files.items()]


def metrics_and_pins(envelope):
    """Return fixed provenance tags and named MLflow measurements for one session."""
    validate(envelope)
    tags = {
        "trollm.measurement_source": "saved-frozen-replay",
        "trollm.execution_platform": envelope["executionPlatform"],
        "trollm.engine": envelope["engine"],
        "trollm.frozen_state": envelope["state"],
    }
    for key, tag in zip(
        HASHES,
        (
            "session_id",
            "report",
            "pack",
            "case_pack",
            "source",
            "model",
            "build",
            "device_profile",
            "settings",
            "classifier",
        ),
    ):
        if envelope[key] is not None:
            tags[f"trollm.{tag}_sha256"] = envelope[key]
    if envelope["failure"] is not None:
        tags["trollm.frozen_failure"] = envelope["failure"]
    metrics = {"frozen_planned_case_count": len(envelope["cases"])}
    if envelope["workerElapsedMs"] is not None:
        metrics["frozen_worker_elapsed_ms"] = envelope["workerElapsedMs"]
    for key, value in envelope["preparation"].items():
        if value is not None:
            metrics[f"frozen_worker_{PREPARATION[key]}"] = value
    hardware = envelope["hardware"]
    if hardware is not None:
        for key, value in hardware.items():
            metrics[f"frozen_worker_{HARDWARE_FIELDS[key]}"] = value
    for row in envelope["cases"]:
        prefix = f"frozen_case_{row['index']:02d}"
        for key, name in zip(CASE_HASHES, ("id", "source_link", "request")):
            tags[f"trollm.{prefix}_{name}_sha256"] = row[key]
        if row["observedSettingsSha256"] is not None:
            tags[f"trollm.{prefix}_observed_settings_sha256"] = row["observedSettingsSha256"]
        metrics[f"{prefix}_outcome_{row['outcome']}"] = 1
        metrics[f"{prefix}_assessment_{row['assessment']}"] = 1
        if row["modelState"] is not None:
            metrics[f"{prefix}_{row['modelState']}"] = 1
        for key, value in row["metrics"].items():
            metrics[f"{prefix}_{CALL_METRICS[key]}"] = value
    return tags, metrics
