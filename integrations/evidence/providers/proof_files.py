"""Bounded, strict JSON input for the optional provider acceptance checks."""

import hashlib
import json
import os
import stat


MAX_BYTES = 64 * 1024


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def finite_number(_):
    raise ValueError("non-finite JSON number")


def load_document(path):
    try:
        # Kubernetes ConfigMap volume entries are symlinks to regular files.
        # O_NONBLOCK allows an accidental FIFO to fail the type check promptly.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
                raise ValueError("invalid file")
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("oversized input")
        value = json.loads(data, object_pairs_hook=unique_object, parse_constant=finite_number)
        if not isinstance(value, dict):
            raise ValueError("expected a JSON object")
        return value
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("invalid or unreadable proof input") from None


def canonical_digest(value):
    content = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
