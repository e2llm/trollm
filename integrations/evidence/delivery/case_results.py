#!/usr/bin/env python3
"""Prepare a portable receiver envelope from a reviewed case pack and JSONL evidence."""

import argparse
import hashlib
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import protocol

FORMAT = "trollm.case-results.v1"
MAX_BYTES = 16 * 1024 * 1024


def prepare(pack_path, observations_paths):
    pack, digest = protocol.load_pack(pack_path)
    records = protocol.load_records(observations_paths, pack, digest)
    protocol.require(bool(records), "No evidence observations supplied.")
    document = {"format": FORMAT, "casePackSha256": digest, "pack": pack, "observations": records}
    data = protocol.canonical(document) + b"\n"
    protocol.require(len(data) <= MAX_BYTES, "Case results exceed the receiver's 16 MiB bound.")
    return data


def checked(document):
    protocol.fields(document, ("format", "casePackSha256", "pack", "observations"))
    protocol.require(document["format"] == FORMAT and protocol.is_digest(document["casePackSha256"]),
                     "Invalid case-results envelope.")
    rows = document["observations"]
    protocol.require(isinstance(rows, list) and 0 < len(rows) <= protocol.MAX_RECORDS,
                     "Invalid case-results observation bound.")
    with tempfile.TemporaryDirectory(prefix="trollm-case-results-") as directory:
        root = Path(directory)
        pack_path, records_path = root / "cases.json", root / "observations.jsonl"
        pack_path.write_bytes(protocol.canonical(document["pack"]))
        with records_path.open("wb") as stream:
            for row in rows:
                stream.write(protocol.canonical(row) + b"\n")
        pack, digest = protocol.load_pack(pack_path)
        protocol.require(digest == document["casePackSha256"], "Reviewed case digest differs.")
        records = protocol.load_records(records_path, pack, digest)
        protocol.require(len(records) == len(rows), "Duplicate observation in immutable envelope.")
    return pack, records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack", type=Path)
    parser.add_argument("observations", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        data = prepare(args.pack, args.observations)
        protocol.write_new_private(args.output,data)
        print(hashlib.sha256(data).hexdigest())
    except protocol.EvidenceError as error:
        parser.exit(1, f"Case results refused: {error}\n")
    except (ValueError, OSError):
        parser.exit(1, "Case results could not be prepared.\n")


if __name__ == "__main__":
    main()
