#!/usr/bin/env python3
"""Unpack one reviewed diagnostic worker ZIP into a new private directory."""

import argparse
import os
from pathlib import Path
import re
import stat
import struct
import tempfile
import zipfile

from verify_segment_archive import MAX_MANIFEST, MAX_PART, EvidenceError, local_file, read_verified_archive, require

MAX_ZIP = 66 * 1024**2
MAX_CONTENT = 64 * 1024**2 + MAX_MANIFEST
MAX_MEMBERS = 526
PART_NAME = re.compile(r"(?:receipts|requests|main|proxy)-[0-9]{3}\.jsonl", re.ASCII)
END = struct.Struct("<4s4H2IH")


def check_directory_limits(stream):
    size = stream.seek(0, os.SEEK_END)
    require(END.size <= size <= MAX_ZIP, "Worker ZIP size exceeds its bounds.")
    stream.seek(-END.size, os.SEEK_END)
    sig, disk, start_disk, here, count, directory_size, start, comment = END.unpack(stream.read(END.size))
    require(sig == b"PK\x05\x06" and disk == start_disk == comment == 0 and 1 <= here == count <= MAX_MEMBERS
            and directory_size <= MAX_MANIFEST and start + directory_size == size - END.size,
            "Invalid worker ZIP directory.")
    # Check the counter before ZipFile allocates a Python object for every central entry.
    stream.seek(start)
    data = stream.read(directory_size)
    offset = 0
    for _ in range(count):
        require(data[offset:offset + 4] == b"PK\x01\x02" and offset + 46 <= len(data), "Invalid ZIP member entry.")
        lengths = struct.unpack_from("<3H", data, offset + 28)
        offset += 46 + sum(lengths)
    require(offset == len(data), "Worker ZIP member count differs.")


def unpack(source, destination):
    destination = Path(destination)
    require(not os.path.lexists(destination), "Choose a new destination directory.")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".trollm-worker-") as temp:
        root = Path(temp) / "worker"
        root.mkdir(mode=0o700)
        names, total = set(), 0
        with local_file(source, MAX_ZIP) as stream:
            check_directory_limits(stream)
            with zipfile.ZipFile(stream) as archive:
                for item in archive.infolist():
                    name = item.filename
                    limit = MAX_MANIFEST if name == "manifest.json" else MAX_PART
                    require(name == item.orig_filename and name not in names and (name == "manifest.json" or PART_NAME.fullmatch(name))
                            and not item.flag_bits & 1 and item.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)
                            and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                            and 0 < item.file_size <= limit, "Unexpected or oversized worker ZIP member.")
                    total += item.file_size
                    require(total <= MAX_CONTENT, "Worker ZIP exceeds the total content limit.")
                    with archive.open(item) as member:
                        raw = member.read(limit + 1)
                    require(len(raw) == item.file_size, "Worker ZIP member length differs.")
                    with os.fdopen(os.open(root / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
                        out.write(raw)
                    names.add(name)
        require("manifest.json" in names, "Worker ZIP has no final manifest.")
        manifest, _, report = read_verified_archive(root / "manifest.json")
        expected = {"manifest.json"} | {part["file"] for meta in manifest["streams"].values() for part in meta["parts"]}
        require(names == expected, "Worker ZIP and manifest list different files.")
        destination.mkdir(mode=0o700)
        try:
            root.rename(destination)
        except OSError:
            destination.rmdir()
            raise
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New directory for this worker")
    args = parser.parse_args()
    try:
        report = unpack(args.zip, args.output)
        print(f"Verified {sum(s['records'] for s in report['streams'].values())} retained stream records.")
    except EvidenceError as error:
        parser.exit(1, str(error) + "\n")
    except (OSError, ValueError, EOFError, KeyError, TypeError, RuntimeError, struct.error, zipfile.BadZipFile):
        parser.exit(1, "Unable to open and verify the selected worker ZIP.\n")


if __name__ == "__main__":
    main()
