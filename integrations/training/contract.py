"""Shared bounds, fingerprints, and grouping rules for private dataset rows."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

MAX_APPROVAL = 1024 * 1024
MAX_RUNS = 64
MAX_ROWS = 1024
MAX_DATASET = 16 * 1024 * 1024
MAX_PROMPT = 8192
MAX_LABEL = 1024
SPLITS = ("train", "test")
APPROVAL_FORMAT = "trollm.dataset-approval.v1"
PREPARATION_CONSENT = "datasetPreparation"
SHA = re.compile(r"[0-9a-f]{64}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


class TrainingError(ValueError):
    """A bounded, content-free diagnostic suitable for a shared log."""


def require(condition, message):
    if not condition:
        raise TrainingError(message)


def fields(value, expected):
    require(isinstance(value, dict) and set(value) == set(expected), "Unexpected JSON fields.")
    return value


def identifier(value):
    require(isinstance(value, str) and IDENTIFIER.fullmatch(value), "Invalid identifier.")
    return value


def text(value, maximum):
    require(isinstance(value, str) and value.strip() and "\x00" not in value, "Expected nonempty text.")
    require(len(value.encode("utf-8")) <= maximum, "Dataset text exceeds its byte bound.")
    return value


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(value):
    return sha(value.encode("utf-8"))


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"


def document(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate JSON field.")
        return obj

    def finite(_):
        raise TrainingError("Non-finite JSON number.")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=finite)


def bounded(path, maximum):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        state = os.fstat(stream.fileno())
        require(stat.S_ISREG(state.st_mode) and state.st_size <= maximum, "Expected a bounded regular file.")
        data = stream.read(maximum + 1)
    require(len(data) <= maximum, "File grew beyond its byte bound.")
    return data


def private_file(path, body):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(body)


def canonical_prompt(prompt):
    # Also catch cosmetically different duplicates in separately supplied records.
    normalized = unicodedata.normalize("NFKC", prompt).casefold()
    return fingerprint(" ".join(normalized.split()))


class SplitGuard:
    def __init__(self):
        self.groups = {"run": {}, "scenario": {}, "prompt": {}}
        self.labels = {}

    def observe(self, split, row):
        prompt = canonical_prompt(row["prompt"])
        for key, value in (("run", row["runId"]), ("scenario", row["scenario"]), ("prompt", prompt)):
            seen = self.groups[key]
            require(seen.setdefault(value, split) == split, f"Cross-split leakage through shared {key}.")
        label = row["labelSha256"]
        require(self.labels.setdefault(prompt, label) == label, "Duplicate prompt has conflicting labels.")


def validate_row(row):
    fields(row, ("runId", "scenario", "caseId", "prompt", "label", "promptSha256", "labelSha256"))
    for key in ("runId", "scenario", "caseId"):
        identifier(row[key])
    for key, maximum in (("prompt", MAX_PROMPT), ("label", MAX_LABEL)):
        value = text(row[key], maximum)
        require(fingerprint(value) == row[key + "Sha256"], "Dataset row fingerprint mismatch.")


def load_dataset(root):
    """Verify the digests, rows, and split grouping of an exported dataset."""
    root = Path(root)
    manifest_raw = bounded(root / "manifest.json", MAX_APPROVAL)
    manifest = fields(document(manifest_raw), ("format", "approvalSha256", "sources", "splits"))
    require(manifest["format"] == "trollm.training-dataset.v1"
            and isinstance(manifest["approvalSha256"], str) and SHA.fullmatch(manifest["approvalSha256"]),
            "Dataset manifest is invalid.")
    by_split = fields(manifest["splits"], SPLITS)
    guard = SplitGuard()
    loaded = {}
    remaining = MAX_DATASET
    seen = set()
    for split in SPLITS:
        spec = fields(by_split[split], ("sha256", "rows", "distinctPrompts", "runs", "scenarios"))
        body = bounded(root / f"{split}.jsonl", remaining)
        remaining -= len(body)
        require(sha(body) == spec["sha256"], "Dataset split fingerprint mismatch.")
        rows = []
        for line in body.split(b"\n")[:-1]:
            row = document(line)
            validate_row(row)
            guard.observe(split, row)
            identity = (row["runId"], row["caseId"])
            require(identity not in seen, "Duplicate dataset case identity.")
            seen.add(identity)
            rows.append(row)
        require(body.endswith(b"\n") and 0 < len(rows) == spec["rows"] and len(seen) <= MAX_ROWS,
                "Dataset split row count is invalid.")
        require(spec["distinctPrompts"] == len({canonical_prompt(row["prompt"]) for row in rows})
                and spec["runs"] == len({row["runId"] for row in rows})
                and spec["scenarios"] == len({row["scenario"] for row in rows}),
                "Dataset split group counts are invalid.")
        loaded[split] = rows
    return loaded, sha(manifest_raw)
