#!/usr/bin/env python3
"""Import token rates from a local Qualcomm AI Hub Models LLM perf.yaml."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

import yaml

import protocol


MAX_BYTES = 2 * 1024 * 1024
MAX_CONFIGURATIONS = 4096
SOURCE_NAME = "Qualcomm AI Hub Models"
REVISION = re.compile(
    r"(?:v?\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?|refs/tags/[A-Za-z0-9][A-Za-z0-9._+/-]*"
    r"|[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", re.ASCII
)
RATES = {
    "prefill_tokens_per_second": "prefillTokensPerSecond",
    "tokens_per_second": "generationTokensPerSecond",
}


class ScorecardError(ValueError):
    """A bounded, content-free diagnostic for an invalid scorecard."""


class ScorecardLoader(yaml.SafeLoader):
    depth = nodes = 0

    def compose_node(self, parent, index):
        self.depth += 1
        self.nodes += 1
        if self.depth > 48 or self.nodes > 65536:
            raise ScorecardError("YAML exceeds the nesting or node limit")
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            raise ScorecardError("expected a YAML mapping")
        # The catalog uses explicit fields. Merges can obscure duplicates and
        # can expand a small set of aliases into a very large mapping.
        if any(key.tag == "tag:yaml.org,2002:merge" for key, _ in node.value):
            raise ScorecardError("YAML merge keys are unsupported")
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise ScorecardError("duplicate YAML field")
        return mapping


def label(value, location):
    if not isinstance(value, str) or not value.strip() or len(value) > 128 or not value.isprintable():
        raise ScorecardError(f"{location} must be a printable label of 1–128 characters")
    return value


def configuration(group, location):
    dimensions = (("component", "model"), ("device", "device"), ("runtime", "runtime"), ("precision", "precision"))
    data = {
        field: label(group.get(key), f"{location}.{key}")
        for key, field in dimensions
    }
    versions = group.get("tool_versions")
    if versions is None:
        versions = {}
    if not isinstance(versions, dict) or len(versions) > 16:
        raise ScorecardError(f"{location}.tool_versions must be a bounded mapping")
    data["toolVersions"] = {
        label(key, f"{location}.tool_versions key"): label(value, f"{location}.tool_versions value")
        for key, value in versions.items()
    }
    return data


def measurement(item, location):
    if not isinstance(item, dict):
        raise ScorecardError(f"{location} must be a mapping")
    context = item.get("context_length")
    if context is not None and (type(context) is not int or not 0 < context < 2**32):
        raise ScorecardError(f"{location}.context_length must be a positive unsigned 32-bit integer")
    compute = item.get("desired_compute_unit")
    if compute is not None:
        compute = label(compute, f"{location}.desired_compute_unit")

    metrics = {}
    for key, name in RATES.items():
        value = item.get(key)
        if value is None:
            continue
        if type(value) not in (float, int) or not 0 <= value <= sys.float_info.max:
            raise ScorecardError(f"{location}.{key} must be a finite nonnegative number")
        metrics[name] = value
    if not metrics:
        raise ScorecardError(f"{location} contains no supported token rate")
    return {"contextTokens": context, "requestedCompute": compute}, metrics


def import_scorecard(raw, revision, expected_sha256=None, device=None):
    if len(raw) > MAX_BYTES:
        raise ScorecardError("scorecard exceeds the 2 MiB input limit")
    if len(revision) > 128 or not REVISION.fullmatch(revision):
        raise ScorecardError("supply a release tag such as v0.67.0 or a full Git commit")
    sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and sha != expected_sha256.lower():
        raise ScorecardError("scorecard SHA-256 does not match the supplied digest")
    try:
        document = yaml.load(raw.decode("utf-8"), Loader=ScorecardLoader)
    except ScorecardError:
        raise
    except (ValueError, yaml.YAMLError, OverflowError) as error:
        raise ScorecardError("invalid UTF-8 scorecard YAML") from error

    groups = document.get("performance_metrics") if isinstance(document, dict) else None
    if not isinstance(groups, list) or len(groups) > MAX_CONFIGURATIONS:
        raise ScorecardError("expected a bounded performance_metrics list")
    source = {"kind": "vendorReference", "name": SOURCE_NAME, "sha256": sha, "revision": revision}
    records = {}
    visited = 0
    for index, group in enumerate(groups):
        location = f"performance_metrics[{index}]"
        if not isinstance(group, dict):
            raise ScorecardError(f"{location} must be a mapping")
        if "llm_metrics" not in group or (device is not None and group.get("device") != device):
            continue
        items = group["llm_metrics"]
        if not isinstance(items, list):
            raise ScorecardError(f"{location}.llm_metrics must be a list")
        visited += len(items)
        if visited > MAX_CONFIGURATIONS:
            raise ScorecardError("too many LLM configurations")
        base = configuration(group, location)
        for number, item in enumerate(items):
            dimensions, metrics = measurement(item, f"{location}.llm_metrics[{number}]")
            config = base | dimensions
            identity = json.dumps([source, config], sort_keys=True, separators=(",", ":")).encode("ascii")
            record_id = "qualcomm-" + hashlib.sha256(identity).hexdigest()
            record = {
                "format": "trollm.evidence.v1", "id": record_id, "axis": "deviceFitness",
                "source": source, "data": config | {"metrics": metrics},
            }
            if record_id in records and records[record_id] != record:
                raise ScorecardError("conflicting token rates for the same LLM configuration")
            records[record_id] = record
    if not records:
        raise ScorecardError("no matching LLM configurations in the scorecard")
    return records.values()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scorecard", type=Path, help="local Qualcomm AI Hub Models perf.yaml")
    parser.add_argument("--revision", required=True, help="catalog release tag, refs/tags/... or full Git commit")
    parser.add_argument("--expect-sha256", help="verify the original file bytes against this digest")
    parser.add_argument("--device", help="emit just the exact catalog device label")
    args = parser.parse_args()
    try:
        with protocol.local_file(args.scorecard, MAX_BYTES) as stream:
            records = import_scorecard(stream.read(MAX_BYTES + 1), args.revision, args.expect_sha256, args.device)
        for record in records:
            line = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            sys.stdout.buffer.write(line.encode("utf-8") + b"\n")
    except (protocol.EvidenceError, ScorecardError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    except OSError:
        parser.exit(1, "Cannot read local scorecard or write output.\n")


if __name__ == "__main__":
    main()
