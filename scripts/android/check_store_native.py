#!/usr/bin/env python3
"""Check 16 KiB ZIP and ELF load alignment of an ordinary APK or its APK splits."""
import argparse
from pathlib import Path
import struct
import subprocess
import sys
from zipfile import BadZipFile, ZIP_STORED, ZipFile


PAGE = 16 * 1024
MACHINES = {"arm64-v8a": 183, "x86_64": 62}
ELF64 = struct.Struct("<16sHHIQQQIHHHHHH")
PROGRAM64 = struct.Struct("<IIQQQQQQ")


def check_loads(stream, file_size, abi):
    header = stream.read(ELF64.size)
    if len(header) != ELF64.size:
        raise ValueError("truncated ELF header")
    ident, kind, machine, ver, _, start, _, _, _, stride, count, _, _, _ = ELF64.unpack(header)
    if ident[:7] != b"\x7fELF\x02\x01\x01" or kind != 3 or machine != MACHINES[abi] or ver != 1:
        raise ValueError(f"expected a little-endian {abi} ELF64 shared object")
    if not count or stride != PROGRAM64.size or start < ELF64.size or start + stride * count > file_size:
        raise ValueError("invalid ELF program-header table")

    stream.seek(start)
    loads = 0
    for _ in range(count):
        segment = stream.read(stride)
        if len(segment) != stride:
            raise ValueError("truncated ELF program header")
        kind, _, offset, address, _, _, _, align = PROGRAM64.unpack(segment)
        if kind != 1:  # PT_LOAD
            continue
        loads += 1
        if align < PAGE or align & (align - 1) or offset % align != address % align:
            raise ValueError(f"PT_LOAD is incompatible with 16 KiB pages (p_align={align})")
    if not loads:
        raise ValueError("missing PT_LOAD")


def check_apks(apks, zipalign):
    errors = []
    found = set()
    for apk in apks:
        check = subprocess.run([zipalign, "-c", "-P", "16", "4", str(apk)], check=False)
        if check.returncode:
            errors.append(f"{apk.name}: SDK zipalign failed (exit {check.returncode})")
        with ZipFile(apk) as archive:
            names = set()
            for member in archive.infolist():
                parts = member.filename.split("/")
                if len(parts) != 3 or parts[0] != "lib" or not parts[2].endswith(".so"):
                    continue
                abi = parts[1]
                if abi == "armeabi-v7a":
                    continue
                if abi not in MACHINES:
                    errors.append(f"{apk.name}: unrecognized native ABI {abi}")
                    continue
                if member.filename in names:
                    errors.append(f"{apk.name}: duplicate native library {member.filename}")
                    continue
                names.add(member.filename)
                found.add(abi)
                if member.compress_type != ZIP_STORED:
                    errors.append(f"{apk.name}: {member.filename}: expected an uncompressed native library")
                try:
                    with archive.open(member) as stream:
                        check_loads(stream, member.file_size, abi)
                except ValueError as error:
                    errors.append(f"{apk.name}: {member.filename}: {error}")
    for abi in sorted(MACHINES.keys() - found):
        errors.append(f"Missing {abi} native libraries across the supplied APKs")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", nargs="+", type=Path, help="universal APK or complete set including both 64-bit ABIs")
    parser.add_argument("--zipalign", default="zipalign", help="SDK Build Tools zipalign executable")
    args = parser.parse_args()
    try:
        errors = check_apks(args.apk, args.zipalign)
    except (OSError, BadZipFile, RuntimeError, EOFError) as error:
        parser.exit(1, f"Could not inspect APKs: {error}\n")
    if errors:
        parser.exit(1, "\n".join(errors) + "\n")
    print("16 KiB ZIP and ELF load alignment verified for arm64-v8a and x86_64.")


if __name__ == "__main__":
    sys.exit(main())
