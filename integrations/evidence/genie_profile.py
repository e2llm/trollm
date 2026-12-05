#!/usr/bin/env python3
"""Verify and normalize an observed Genie --profile JSON with local provenance."""

import argparse
import hashlib
import math
from pathlib import Path
import re
import sys

import protocol

LIMIT = 2 * 1024 * 1024
DIGESTS = {
    "profile": LIMIT, "config": LIMIT, "prompt": 65536,
    "compiledModel": 32 * 1024**3, "runner": 256 * 1024**2,
    "genieLibrary": 256 * 1024**2, "htpLibrary": 256 * 1024**2,
}
METRICS = {
    "num-prompt-tokens", "prompt-processing-rate", "time-to-first-token",
    "num-generated-tokens", "token-generation-rate", "token-generation-time",
}
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:[.][A-Za-z0-9]+){0,2}", re.ASCII)


def read(path, limit):
    with protocol.local_file(path, limit) as file:
        raw = file.read(limit + 1)
    protocol.require(len(raw) <= limit, "Input exceeds its limit.")
    return raw


def file_hash(path, limit):
    with protocol.local_file(path, limit) as file:
        digest = hashlib.sha256()
        remaining = limit
        while block := file.read(1024 * 1024):
            remaining -= len(block)
            protocol.require(remaining >= 0, "Input exceeds its limit.")
            digest.update(block)
    return digest.hexdigest()


def label(value):
    return isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable() and bool(value.strip())


def parse_provenance(provenance):
    protocol.fields(provenance, ("format", "runtime", "device", "model", "run", "sha256"))
    protocol.require(provenance["format"] == "trollm.genie-profile-provenance.v1", "Unknown provenance format.")
    runtime, device, model, run, pins = (
        provenance[name] for name in ("runtime", "device", "model", "run", "sha256")
    )
    protocol.fields(runtime, ("qairtVersion", "backend"))
    protocol.require(runtime["backend"] == "QnnHtp" and isinstance(runtime["qairtVersion"], str)
                     and VERSION.fullmatch(runtime["qairtVersion"]), "Require a pinned QAIRT HTP runtime.")
    protocol.fields(device, ("manufacturer", "model", "soc", "firmware", "androidSdk", "abi"))
    protocol.require(all(label(device[k]) for k in ("manufacturer", "model", "soc", "firmware"))
                     and protocol.uint(device["androidSdk"], 32) and device["androidSdk"] >= 33
                     and device["abi"] == "arm64-v8a", "Invalid physical device identity.")
    protocol.fields(model, ("name", "revision", "precision"))
    protocol.require(all(label(value) for value in model.values()), "Invalid compiled model identity.")
    protocol.fields(run, ("loadState", "captureTimestampUtc"),
                    ("casePackSha256", "caseId", "repeat"))
    protocol.require(run["loadState"] in ("cold", "warm", "unknown") and
                     isinstance(run["captureTimestampUtc"], str)
                     and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", run["captureTimestampUtc"]),
                     "Invalid profiling trial identity.")
    if "casePackSha256" in run or "caseId" in run or "repeat" in run:
        protocol.require(set(run) == {"loadState", "captureTimestampUtc", "casePackSha256", "caseId", "repeat"}
                         and protocol.is_digest(run["casePackSha256"]) and
                         protocol.uint(run["repeat"], 32) and run["repeat"] > 0, "Incomplete reviewed case identity.")
        protocol.identifier(run["caseId"])
    protocol.fields(pins, DIGESTS)
    protocol.require(all(protocol.is_digest(value) for value in pins.values()), "Invalid provenance digest.")
    return pins


def triplet(value):
    protocol.fields(value, ("major", "minor", "patch"))
    protocol.require(all(protocol.uint(v, 32) for v in value.values()), "Invalid Genie profile version.")
    return ".".join(str(value[k]) for k in ("major", "minor", "patch"))


def parse_genie(profile):
    protocol.fields(profile, ("header", "metadata", "components"), ("traceEvents",))
    header, metadata, components = (profile[k] for k in ("header", "metadata", "components"))
    protocol.fields(header, ("header_version", "version", "artifact_type"))
    protocol.fields(metadata, ("timestamp",))
    protocol.require(label(header["artifact_type"]) and protocol.uint(metadata["timestamp"]),
                     "Invalid Genie profile header.")
    protocol.require(isinstance(components, list) and len(components) == 1, "Expected one profiled dialog.")
    component = components[0]
    protocol.fields(component, ("name", "type", "events"))
    events = component["events"]
    protocol.require(component["type"] == "dialog" and label(component["name"]) and
                     isinstance(events, list) and 1 <= len(events) <= 3, "Expected one text query per profile.")
    query = None
    seen = set()
    previous_stop = 0
    for event in events:
        protocol.fields(event, ("type", "duration", "start", "stop"), METRICS | {"init-time"})
        kind = event["type"]
        protocol.require(kind in ("GenieDialog_create", "GenieDialog_query", "GenieDialog_free") and kind not in seen,
                         "Expected a single text query and its lifecycle.")
        seen.add(kind)
        protocol.require(all(protocol.uint(event[k]) for k in ("duration", "start", "stop")) and
                         previous_stop <= event["start"] <= event["stop"], "Invalid Genie timing order.")
        previous_stop = event["stop"]
        if kind == "GenieDialog_query":
            query = event
    protocol.require(query is not None and METRICS <= query.keys(), "Required Genie query metrics are missing.")
    metrics = {}
    for key in sorted(METRICS):
        metric = query[key]
        protocol.fields(metric, ("value", "unit"))
        n, unit = metric["value"], metric["unit"]
        protocol.require(type(n) in (int, float) and 0 <= n <= sys.float_info.max and math.isfinite(n)
                         and label(unit), "Invalid Genie metric.")
        if key.startswith("num-"):
            protocol.require(protocol.uint(n, 32), "Invalid Genie token count.")
        metrics[key] = metric
    protocol.require(metrics["num-prompt-tokens"]["value"] > 0 and metrics["num-generated-tokens"]["value"] > 0,
                     "Genie profile contains no observed generation.")
    return {
        "headerVersion": triplet(header["header_version"]), "profileVersion": triplet(header["version"]),
        "artifactType": header["artifact_type"], "nativeTimestamp": metadata["timestamp"],
        "boundary": "GenieDialog_query", "metrics": metrics,
    }


def verify_normalized(document):
    """Verify the emitted envelope without claiming access to the original vendor files."""
    protocol.fields(document, ("format", "source", "computeEvidence", "contextTokens", "provenance", "observed"))
    protocol.require(document["format"] == "trollm.genie-device-profile.v1"
                     and document["source"] == "operator-attested-physical-device"
                     and document["computeEvidence"] ==
                     "profile-and-config-bound; hardware residency requires independent backend evidence"
                     and protocol.uint(document["contextTokens"], 32) and document["contextTokens"] > 0,
                     "Invalid normalized Genie profile.")
    parse_provenance(document["provenance"])
    observed = document["observed"]
    protocol.fields(observed, ("headerVersion", "profileVersion", "artifactType", "nativeTimestamp", "boundary", "metrics"))
    protocol.require(observed["boundary"] == "GenieDialog_query" and label(observed["artifactType"])
                     and protocol.uint(observed["nativeTimestamp"])
                     and all(isinstance(observed[key], str) and VERSION.fullmatch(observed[key])
                             for key in ("headerVersion", "profileVersion")), "Invalid Genie tool observation.")
    metrics = observed["metrics"]
    protocol.fields(metrics, METRICS)
    for name, metric in metrics.items():
        protocol.fields(metric, ("value", "unit"))
        value = metric["value"]
        protocol.require(type(value) in (int, float) and 0 <= value <= sys.float_info.max
                         and math.isfinite(value) and label(metric["unit"]), "Invalid Genie measurement.")
        if name.startswith("num-"):
            protocol.require(protocol.uint(value, 32) and value > 0, "Invalid Genie token count.")
    return document


def import_profile(provenance, files):
    pins = parse_provenance(provenance)
    protocol.require(set(files) == DIGESTS.keys(), "Missing local profiling input.")
    materialized = {}
    for key, limit in DIGESTS.items():
        if key in ("profile", "config"):
            materialized[key] = read(files[key], limit)
            actual = hashlib.sha256(materialized[key]).hexdigest()
        else:
            actual = file_hash(files[key], limit)
        protocol.require(actual == pins[key], f"Original {key} bytes do not match the provenance digest.")

    config = protocol.document(materialized["config"])
    dialog = config.get("dialog")
    engine = dialog.get("engine") if isinstance(dialog, dict) else None
    backend = engine.get("backend") if isinstance(engine, dict) else None
    context = dialog.get("context") if isinstance(dialog, dict) else None
    context_tokens = context.get("size") if isinstance(context, dict) else None
    protocol.require(isinstance(backend, dict) and backend.get("type") == "QnnHtp" and
                     protocol.uint(context_tokens, 32) and context_tokens > 0,
                     "Require an HTP text dialog configuration with a known context size.")
    return {
        "format": "trollm.genie-device-profile.v1",
        "source": "operator-attested-physical-device",
        "computeEvidence": "profile-and-config-bound; hardware residency requires independent backend evidence",
        "contextTokens": context_tokens,
        "provenance": provenance,
        "observed": parse_genie(protocol.document(materialized["profile"])),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provenance", type=Path)
    for key in DIGESTS:
        flag = re.sub(r"([A-Z])", r"-\1", key).lower()
        parser.add_argument(f"--{flag}", required=True, type=Path, dest=key)
    args = parser.parse_args()
    try:
        provenance = protocol.document(read(args.provenance, 32 * 1024))
        result = import_profile(provenance, {key: getattr(args, key) for key in DIGESTS})
        sys.stdout.buffer.write(protocol.canonical(result) + b"\n")
    except (protocol.EvidenceError, OSError, ValueError, OverflowError, RecursionError) as error:
        if isinstance(error, protocol.EvidenceError):
            parser.exit(1, f"Genie import: {error}\n")
        parser.exit(1, "Genie import: invalid or unreadable local profiling input.\n")


if __name__ == "__main__":
    main()
