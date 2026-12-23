import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import check_store_bundle as check


class StoreBundleTests(unittest.TestCase):
    def test_language_dimension_must_be_explicitly_disabled(self):
        def config(dimensions):
            return {'optimizations': {'splitsConfig': {'splitDimension': dimensions}}}

        dimension = {'value': 'LANGUAGE', 'negate': True}
        check.require_language_resources_in_base(config([{'value': 'ABI'}, dimension]))
        for dimensions in ([], [{'value': 'LANGUAGE'}], [{'value': 'LANGUAGE', 'negate': False}],
                           [dimension, dimension]):
            with self.subTest(dimensions=dimensions), self.assertRaisesRegex(ValueError, 'disable language splits'):
                check.require_language_resources_in_base(config(dimensions))

    def test_original_bundle_requires_full_ordinary_native_set_and_no_signatures(self):
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder) / 'ordinary.aab'
            names = [f'base/lib/{abi}/{lib}' for abi in check.ABIS for lib in check.REQUIRED_LIBRARIES]
            for entries, error in [
                (names, None),
                (names[:-1], 'each ordinary native library'),
                ([*names, 'base/lib/x86/libjnidispatch.so'], 'unexpected native ABI'),
                ([*names, 'META-INF/CERT.RSA'], 'JAR signature'),
            ]:
                with ZipFile(bundle, 'w') as archive:
                    for entry in entries:
                        archive.writestr(entry, b'synthetic')
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        check.verify_original(bundle)
                else:
                    check.verify_original(bundle)

    def test_compares_each_native_payload_across_unsigned_packages(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            apk, bundle = root / 'ordinary.apk', root / 'ordinary.aab'
            for file, prefix in ((apk, ''), (bundle, 'base/')):
                with ZipFile(file, 'w') as package:
                    for abi in check.ABIS:
                        package.writestr(f'{prefix}lib/{abi}/libtrollm_uniffi.so', abi.encode())
            self.assertEqual(check.compare_packaged_native(apk, bundle), len(check.ABIS))
            with ZipFile(bundle, 'a') as package:
                package.writestr('base/lib/x86_64/libjnidispatch.so', b'missing from apk')
            with self.assertRaisesRegex(ValueError, 'native libraries differ'):
                check.compare_packaged_native(apk, bundle)

    def test_apks_reader_rejects_traversal_and_restricts_expansion(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for entry, error in [
                ('splits/base-master.apk', None),
                ('../base-master.apk', 'Invalid or duplicate'),
                ('splits/../../base-master.apk', 'Invalid or duplicate'),
                ('/splits/base-master.apk', 'Invalid or duplicate'),
            ]:
                with ZipFile(root / 'signed.apks', 'w') as archive:
                    archive.writestr(entry, b'synthetic')
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        check.unpack_splits(root / 'signed.apks', root)
                else:
                    found = check.unpack_splits(root / 'signed.apks', root)
                    self.assertEqual(found[entry].read_bytes(), b'synthetic')
            with patch.object(check, 'MAX_APK_BYTES', 0):
                with self.assertRaisesRegex(ValueError, 'exceeds size'):
                    check.unpack_splits(root / 'signed.apks', root)
