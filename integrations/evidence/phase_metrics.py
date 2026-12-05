"""Validate and project numeric evidence from a host Perfetto analysis."""

import hashlib
import json

if __package__:
    from . import protocol
else:
    import protocol


FORMAT = "trollm.android-phase-metrics.v1"
PHASES = ("verify", "load", "prepare", "prefill", "decode", "call")
COVERAGE = ("matched", "absent", "ambiguous", "unfinished")
CPU_SCOPES = {"markerThread": "marker_thread", "knownProcessThreads": "known_process_threads"}
CPU_SHARED_STATUSES = ("unsupported_trace_format", "empty_window", "trace_loss_reported")
CPU_STATUSES = (*CPU_SHARED_STATUSES, "observed", "inconsistent_intervals", "no_closed_overlap", "process_unavailable")
RAIL_NO_ROWS = ("unsupported_trace_format", "unsupported_rail_identity",
                "invalid_rail_samples", "no_rail_samples")
RAIL_WITHHELD = ("trace_loss_reported", "outside_rail_epoch")
RAIL_UNUSABLE = ("missing_energy", "unsafe_precision", "conflicting_samples",
                 "single_sample_time", "counter_reset")
MAX_BYTES = 1024 * 1024
MAX_RECEIPTS = 128
MAX_RAIL_TRACKS = 257
MAX_RAIL_ROWS = 1024
MAX_MEASUREMENT_BITS = 53
SPLIT = " Narrow the export with --receipt-seq and --phase."


def check_wire(raw):
    protocol.require(len(raw) <= MAX_BYTES, "Phase metrics archive exceeds its limit.")
    # Python normally decodes the signed integer token -0 as 0. The receiver
    # accepts unsigned integer tokens. Inspect integer tokens only if needed.
    if b"-0" in raw:
        def unsigned_integer(token):
            protocol.require(not token.startswith("-"), "Expected an unsigned phase metrics integer.")
            return int(token)

        json.loads(raw, parse_int=unsigned_integer)


def validate_selection(selection):
    protocol.fields(selection, ("receiptSeq", "phase", "cpuScheduling", "railEnergy"))
    seq, phase = selection["receiptSeq"], selection["phase"]
    cpu, rail = selection["cpuScheduling"], selection["railEnergy"]
    protocol.require((seq is None or protocol.uint(seq) and seq > 0)
                     and (phase is None or phase in PHASES)
                     and type(cpu) is bool and type(rail) is bool and (cpu or rail),
                     "Invalid phase metrics selection.")


def validate_cpu(cpu, duration):
    protocol.fields(cpu, CPU_SCOPES)
    for scope, measurement in cpu.items():
        protocol.fields(measurement, ("status", "observedRunningNs", "overlapSliceCount"))
        status, running, count = (measurement[key] for key in
                                  ("status", "observedRunningNs", "overlapSliceCount"))
        protocol.require(status in CPU_STATUSES
                         and (status != "process_unavailable" or scope == "knownProcessThreads"),
                         "Unknown CPU scheduling status for this scope.")
        protocol.require(status == "unsupported_trace_format" or (status == "empty_window") == (duration == 0),
                         "CPU scheduling status differs from the phase duration.")
        if status == "observed":
            protocol.require(duration > 0 and protocol.uint(running, MAX_MEASUREMENT_BITS)
                             and protocol.uint(count, MAX_MEASUREMENT_BITS) and 0 < count <= running,
                             "Invalid observed CPU scheduling measurement.")
        else:
            protocol.require(running is None and count is None,
                             "Unavailable CPU scheduling cannot carry a measurement.")
    marker, process = (cpu[scope] for scope in CPU_SCOPES)
    marker_status, process_status = marker["status"], process["status"]
    if marker_status in CPU_SHARED_STATUSES or process_status in CPU_SHARED_STATUSES:
        protocol.require(marker_status == process_status, "CPU status differs between scopes.")
    if marker_status == "inconsistent_intervals":
        protocol.require(process_status in ("inconsistent_intervals", "process_unavailable"),
                         "Process scheduling omits the inconsistent marker thread.")
    if marker_status == "observed":
        protocol.require(marker["observedRunningNs"] <= duration and process_status != "no_closed_overlap",
                         "CPU scheduling measurement exceeds its scope.")
        if process_status == "observed":
            for key in ("observedRunningNs", "overlapSliceCount"):
                protocol.require(marker[key] <= process[key],
                                 "Process scheduling omits observed marker thread activity.")


def validate_rails(group, duration):
    protocol.fields(group, ("status", "rails"))
    status, rails = group["status"], group["rails"]
    protocol.require(isinstance(rails, list) and len(rails) <= MAX_RAIL_TRACKS,
                     "Invalid phase rail list.")
    tracks, statuses = set(), set()
    for row in rails:
        protocol.fields(row, ("trackId", "status", "sampleCount", "coveredNs", "energyDeltaUj"))
        track, state, samples, covered, delta = (row[key] for key in
                                                 ("trackId", "status", "sampleCount", "coveredNs", "energyDeltaUj"))
        protocol.require(protocol.uint(track, 32) and track not in tracks
                         and state in ("observed", *RAIL_WITHHELD, *RAIL_UNUSABLE)
                         and protocol.uint(samples, MAX_MEASUREMENT_BITS) and samples > 0,
                         "Invalid or duplicate phase rail track.")
        tracks.add(track)
        statuses.add(state)
        protocol.require(covered is None or protocol.uint(covered, MAX_MEASUREMENT_BITS)
                         and 0 < covered <= duration and samples >= 2,
                         "Invalid rail coverage.")
        if state == "observed":
            protocol.require(covered is not None and protocol.uint(delta, MAX_MEASUREMENT_BITS),
                             "Invalid observed energy delta.")
        else:
            protocol.require(delta is None, "Unavailable energy cannot carry a delta.")
        if state in ("single_sample_time", "outside_rail_epoch"):
            protocol.require(covered is None, "Rail status cannot carry coverage.")
        if state == "conflicting_samples":
            protocol.require(samples >= (2 if covered is None else 3),
                             "Rail sample count cannot account for the conflicting pair.")
        if state == "counter_reset":
            protocol.require(covered is not None, "Rail counter reset requires distinct sample times.")
    if status in RAIL_NO_ROWS:
        consistent = not rails
    elif status in RAIL_WITHHELD:
        consistent = not statuses or statuses == {status}
    elif status == "observed":
        consistent = "observed" in statuses and statuses.issubset(("observed", *RAIL_UNUSABLE))
    elif status == "no_usable_delta":
        consistent = bool(statuses) and statuses.issubset(RAIL_UNUSABLE)
    else:
        consistent = False
    protocol.require(consistent, "Rail group status differs from its track statuses.")
    return len(rails)


def validate(envelope):
    """Validate the complete numeric archive before any projection."""
    protocol.fields(envelope, ("format", "traceSha256", "checkpointSha256", "analysisSha256",
                               "selection", "coverage", "phases"))
    protocol.require(envelope["format"] == FORMAT and all(
        protocol.is_digest(envelope[key]) for key in ("traceSha256", "checkpointSha256", "analysisSha256")
    ), "Invalid phase metrics format or input hash.")

    selection, coverage, phases = (envelope[key] for key in ("selection", "coverage", "phases"))
    validate_selection(selection)
    max_matches = (MAX_RECEIPTS if selection["receiptSeq"] is None else 1) * (
        len(PHASES) if selection["phase"] is None else 1
    )
    protocol.fields(coverage, COVERAGE)
    protocol.require(all(protocol.uint(count, MAX_MEASUREMENT_BITS) for count in coverage.values())
                     and sum(coverage.values()) <= max_matches, "Invalid phase match coverage.")
    protocol.require(isinstance(phases, list) and len(phases) == coverage["matched"],
                     "Phase measurements differ from matched coverage.")

    seen, receipts = set(), set()
    rail_rows = 0
    for phase in phases:
        protocol.fields(phase, ("seq", "phase", "durationNs", "cpuScheduling", "railEnergy"))
        seq, name, duration = (phase[key] for key in ("seq", "phase", "durationNs"))
        protocol.require(protocol.uint(seq) and seq > 0 and name in PHASES
                         and selection["receiptSeq"] in (None, seq) and selection["phase"] in (None, name)
                         and (seq, name) not in seen and protocol.uint(duration, MAX_MEASUREMENT_BITS),
                         "Invalid or duplicate phase measurement.")
        seen.add((seq, name))
        receipts.add(seq)
        protocol.require(len(receipts) <= MAX_RECEIPTS, "Too many phase receipt sequences.")

        cpu, rails = phase["cpuScheduling"], phase["railEnergy"]
        protocol.require((cpu is not None) == selection["cpuScheduling"]
                         and (rails is not None) == selection["railEnergy"],
                         "Phase measurement differs from its selectors.")
        if cpu is not None:
            validate_cpu(cpu, duration)
        if rails is not None:
            rail_rows += validate_rails(rails, duration)
            protocol.require(rail_rows <= MAX_RAIL_ROWS, "Too many exported rail rows." + SPLIT)


def build(analysis, *, receipt_seq, phase, cpu_scheduling, rail_energy):
    """Select measurements from the full local analyze result without altering it."""
    selection = dict(receiptSeq=receipt_seq, phase=phase, cpuScheduling=cpu_scheduling, railEnergy=rail_energy)
    validate_selection(selection)
    protocol.require(receipt_seq is None or any(row["seq"] == receipt_seq for row in analysis["modelCalls"]),
                     "Requested receipt sequence is absent from the checkpoint.")
    coverage = dict.fromkeys(COVERAGE, 0)
    phases = []
    for row in analysis["phases"]:
        owners, name = row["receiptSeqs"], row["phase"]
        if not owners or (receipt_seq is not None and receipt_seq not in owners) or (phase is not None and name != phase):
            continue
        status = row["status"]
        coverage[status] += 1
        if status != "matched":
            continue
        seq, = owners
        window, = row["slices"]
        rail = None
        if rail_energy:
            measured = row["railEnergy"]
            rail = {"status": measured["status"], "rails": [
                {key: track[key] for key in ("trackId", "status", "sampleCount", "coveredNs", "energyDeltaUj")}
                for track in measured["rails"]
            ]}
        phases.append({"seq": seq, "phase": name, "durationNs": window["durationNs"],
                       "cpuScheduling": row["cpuScheduling"] if cpu_scheduling else None, "railEnergy": rail})

    envelope = {"format": FORMAT, "traceSha256": analysis["traceSha256"],
                "checkpointSha256": analysis["checkpointSha256"],
                "analysisSha256": hashlib.sha256(protocol.canonical(analysis)).hexdigest(),
                "selection": selection, "coverage": coverage,
                "phases": sorted(phases, key=lambda row: (row["seq"], PHASES.index(row["phase"])))}
    validate(envelope)
    return envelope


def metrics_and_pins(envelope):
    """Return only fixed provenance tags and named numeric measurements."""
    validate(envelope)
    selection = envelope["selection"]
    tags = {"trollm.measurement_source": "operator-supplied-host-perfetto",
            "trollm.trace_sha256": envelope["traceSha256"],
            "trollm.checkpoint_sha256": envelope["checkpointSha256"],
            "trollm.analysis_sha256": envelope["analysisSha256"],
            "trollm.phase_receipt_seq": "all" if selection["receiptSeq"] is None else str(selection["receiptSeq"]),
            "trollm.phase_kind": selection["phase"] or "all",
            "trollm.phase_cpu_scheduling": str(selection["cpuScheduling"]).lower(),
            "trollm.phase_rail_energy": str(selection["railEnergy"]).lower()}
    metrics = {f"phase_coverage_{status}_count": count for status, count in envelope["coverage"].items()}
    for row in envelope["phases"]:
        prefix = f"phase_{row['seq']}_{row['phase']}"
        metrics[f"{prefix}_duration_ns"] = row["durationNs"]
        cpu, rail = row["cpuScheduling"], row["railEnergy"]
        if cpu is not None:
            for scope, name in CPU_SCOPES.items():
                measurement = cpu[scope]
                key = f"{prefix}_cpu_{name}"
                metrics[f"{key}_status_{measurement['status']}"] = 1
                if measurement["observedRunningNs"] is not None:
                    metrics[f"{key}_observed_running_ns"] = measurement["observedRunningNs"]
                    metrics[f"{key}_overlap_slice_count"] = measurement["overlapSliceCount"]
        if rail is not None:
            metrics[f"{prefix}_rail_status_{rail['status']}"] = 1
            for track in rail["rails"]:
                key = f"{prefix}_rail_{envelope['traceSha256']}_{track['trackId']}"
                metrics[f"{key}_status_{track['status']}"] = 1
                metrics[f"{key}_sample_count"] = track["sampleCount"]
                if track["coveredNs"] is not None:
                    metrics[f"{key}_covered_ns"] = track["coveredNs"]
                if track["energyDeltaUj"] is not None:
                    metrics[f"{key}_energy_delta_uj"] = track["energyDeltaUj"]
    return tags, metrics
