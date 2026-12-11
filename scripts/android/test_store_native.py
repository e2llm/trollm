import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import check_store_native as check


def library(abi, segments):
    ident = b"\x7fELF\x02\x01\x01" + bytes(9)
    header = check.ELF64.pack(ident, 3, check.MACHINES[abi], 1, 0, check.ELF64.size,
                              0, 0, check.ELF64.size, check.PROGRAM64.size, len(segments), 0, 0, 0)
    return header + b"".join(check.PROGRAM64.pack(1, 5, offset, address, 0, 0, 0, align)
                             for offset, address, align in segments)


class StoreNativeTest(unittest.TestCase):
    def test_every_load_including_later_segments(self):
        for segments, valid in [
            ([(0, 0, 16384), (0, 0, 65536)], True),
            ([(0, 0, 16384), (0, 0, 4096)], False),
            ([(0, 4096, 16384)], False),
            ([], False),
        ]:
            with self.subTest(segments=segments):
                raw = library("arm64-v8a", segments)
                if valid:
                    check.check_loads(io.BytesIO(raw), len(raw), "arm64-v8a")
                else:
                    with self.assertRaises(ValueError):
                        check.check_loads(io.BytesIO(raw), len(raw), "arm64-v8a")

    def test_zip_pass_does_not_mask_bad_elf_and_splits_require_both_abis(self):
        with tempfile.TemporaryDirectory() as directory:
            arm = Path(directory) / "arm.apk"
            x86 = Path(directory) / "x86.apk"
            for apk, abi in [(arm, "arm64-v8a"), (x86, "x86_64")]:
                with ZipFile(apk, "w") as archive:
                    archive.writestr(f"lib/{abi}/libvalid.so", library(abi, [(0, 0, 16384)]))
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as tool:
                self.assertEqual(check.check_apks([arm, x86], "zipalign"), [])
                self.assertIn("Missing x86_64", check.check_apks([arm], "zipalign")[0])
                with ZipFile(x86, "a") as archive:
                    archive.writestr("lib/x86_64/libextra.so", library("x86_64", [(0, 0, 4096)]))
                errors = check.check_apks([arm, x86], "zipalign")
                self.assertEqual(len(errors), 1)
                self.assertIn("libextra.so", errors[0])
                tool.return_value.returncode = 1
                self.assertTrue(any("zipalign failed" in e for e in check.check_apks([arm, x86], "zipalign")))
