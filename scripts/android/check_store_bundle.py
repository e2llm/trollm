#!/usr/bin/env python3
"""Verify an unsigned ordinary AAB and disposable bundletool splits."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from check_store_native import check_apks

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('apk_check', HERE.parent / 'check-android-apk.py')
apk_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(apk_check)
from release_version import read_version
from android.check_apk_locales import locale_contract, verify_packaged_locales

BUNDLETOOL_VERSION = '1.18.3'
BUNDLETOOL_SHA256 = 'a099cfa1543f55593bc2ed16a70a7c67fe54b1747bb7301f37fdfd6d91028e29'
REQUIRED_LIBRARIES = ('libtrollm_uniffi.so', 'libjnidispatch.so', 'libc++_shared.so')
ABIS = apk_check.ABIS
MAX_APKS = 512
MAX_APK_BYTES = 256 * 1024 * 1024
MAX_SPLIT_BYTES = 512 * 1024 * 1024


def tool(command, description, **options):
    try:
        return subprocess.run(command, capture_output=True, text=True, check=True,
                              timeout=150, **options).stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError(f'{description} failed') from error


def verify_original(bundle):
    apk_check.validate_unsigned_apk(bundle)
    required = {f'base/lib/{abi}/{name}' for abi in ABIS for name in REQUIRED_LIBRARIES}
    with ZipFile(bundle) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or not required <= set(names):
            raise ValueError('AAB must contain each ordinary native library exactly once')
        known = [entry.split('/')[2] for entry in names if re.fullmatch(r'base/lib/[^/]+/[^/]+\.so', entry)]
        if set(known) != set(ABIS):
            raise ValueError('AAB contains an unexpected native ABI')


def native_hashes(package, prefix):
    libraries = {}
    with ZipFile(package) as archive:
        for info in archive.infolist():
            relative = info.filename.removeprefix(prefix)
            if relative == info.filename or not re.fullmatch(r'[^/]+/[^/]+\.so', relative):
                continue
            if relative in libraries or not 0 < info.file_size <= MAX_APK_BYTES:
                raise ValueError('Duplicate, empty or oversized packaged native library')
            with archive.open(info) as stream:
                libraries[relative] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return libraries


def compare_packaged_native(apk, bundle):
    apk_check.validate_unsigned_apk(apk)
    apk_libraries = native_hashes(apk, 'lib/')
    bundle_libraries = native_hashes(bundle, 'base/lib/')
    if not apk_libraries or apk_libraries != bundle_libraries:
        raise ValueError('APK and AAB packaged native libraries differ')
    return len(apk_libraries)


def unpack_splits(apks, destination):
    with ZipFile(apks) as archive:
        entries = [entry for entry in archive.infolist() if entry.filename.endswith('.apk')]
        if (not entries or len(entries) > MAX_APKS
                or any(not 0 < entry.file_size <= MAX_APK_BYTES for entry in entries)
                or sum(entry.file_size for entry in entries) > MAX_SPLIT_BYTES):
            raise ValueError('Generated split archive exceeds size or APK count limit')
        found = {}
        for index, entry in enumerate(entries):
            name = PurePosixPath(entry.filename)
            if (name.is_absolute() or '..' in name.parts or len(name.parts) != 2
                    or name.as_posix() != entry.filename or entry.filename in found):
                raise ValueError('Invalid or duplicate generated APK path')
            path = destination / f'{index}-{name.name}'
            with archive.open(entry) as original, path.open('xb') as copy:
                shutil.copyfileobj(original, copy)
            found[entry.filename] = path
        return found


def check_split_manifest(base, aapt):
    result = apk_check.validate_release_manifest(base, aapt, read_version(), diagnostic=False,
                                                 ordinary_product=True, expected_target_sdk=36)
    return {**result, 'minSdk': 33, 'targetSdk': 36}


def require_language_resources_in_base(config):
    dimensions = config.get('optimizations', {}).get('splitsConfig', {}).get('splitDimension', [])
    language = [entry for entry in dimensions if entry.get('value') == 'LANGUAGE']
    if len(language) != 1 or language[0].get('negate') is not True:
        raise ValueError('Bundle config must disable language splits for offline language selection')


def verify(bundle, bundletool, aapt, zipalign, notices, source_revision=None, native_apk=None):
    source_digest = apk_check.sha256_file(bundle)
    if apk_check.sha256_file(bundletool) != BUNDLETOOL_SHA256:
        raise ValueError('bundletool JAR differs from the pinned public artifact')
    verify_original(bundle)
    expected_locales = locale_contract()
    same_native = None
    if native_apk is not None:
        apk_digest = apk_check.sha256_file(native_apk)
        same_native = {
            'apkSha256': apk_digest,
            'matchingLibraries': compare_packaged_native(native_apk, bundle),
        }
        if expected_locales:
            same_native['verifiedNativeLocales'] = verify_packaged_locales(native_apk, aapt, expected_locales)
        if apk_check.sha256_file(native_apk) != apk_digest:
            raise ValueError('APK changed during native library verification')
    java = ['java', '-Xmx1024m', '-jar', str(bundletool)]
    pinned_bundle = f'--bundle={bundle.absolute()}'
    tool([*java, 'validate', pinned_bundle], 'AAB validation')
    config = json.loads(tool([*java, 'dump', 'config', pinned_bundle], 'AAB config inspection'))
    native = config.get('optimizations', {}).get('uncompressNativeLibraries', {})
    if native.get('enabled') is not True or native.get('alignment') != 'PAGE_ALIGNMENT_16K':
        raise ValueError('Bundle config must request uncompressed PAGE_ALIGNMENT_16K native libraries')
    if expected_locales:
        require_language_resources_in_base(config)
    with TemporaryDirectory(prefix='trollm-bundle-rehearsal-') as directory:
        staging = Path(directory)
        keystore = staging / 'disposable.p12'
        password = secrets.token_hex(16)
        key_environment = dict(os.environ, TROLLM_STORE_TEST_KEY_PASSWORD=password)
        tool(['keytool', '-genkeypair', '-noprompt', '-storetype', 'PKCS12', '-keystore', str(keystore),
              '-alias', 'rehearsal', '-keyalg', 'RSA', '-keysize', '2048', '-validity', '2',
              '-dname', 'CN=trollm disposable split verification',
              '-storepass:env', 'TROLLM_STORE_TEST_KEY_PASSWORD'],
             'Disposable key generation', env=key_environment)
        password_file = staging / 'password'
        password_file.write_text(password + '\n', encoding='ascii')
        password_file.chmod(0o600)
        apks = staging / 'splits.apks'
        tool([*java, 'build-apks', pinned_bundle, '--mode=default', f'--output={apks}',
              f'--ks={keystore}', '--ks-key-alias=rehearsal', f'--ks-pass=file:{password_file}'],
             'All-configuration APK split generation')
        splits = unpack_splits(apks, staging)
        base = splits.get('splits/base-master.apk')
        if base is None:
            raise ValueError('Generated APK set is missing its ordinary base split')
        required = {f'lib/{abi}/{name}' for abi in ABIS for name in REQUIRED_LIBRARIES}
        libraries = set()
        for split in splits.values():
            with ZipFile(split) as contents:
                libraries.update(contents.namelist())
        if not required <= libraries:
            raise ValueError('Generated APK set is missing ordinary native libraries')
        errors = check_apks(splits.values(), zipalign)
        if errors:
            raise ValueError('\n'.join(errors))
        manifest = check_split_manifest(base, aapt)
        notices_digest = apk_check.validate_notices(base, notices)
        if source_revision is not None:
            apk_check.verify_source_revision(bundle, source_revision, dex_prefix='base/dex/')
            apk_check.verify_source_revision(base, source_revision)
        report = {
            'format': 'trollm.android-store-bundle-rehearsal.v1',
            'aabSha256': source_digest, 'bundletoolVersion': BUNDLETOOL_VERSION,
            'bundletoolSha256': BUNDLETOOL_SHA256, 'pageAlignment': 'PAGE_ALIGNMENT_16K',
            'manifest': manifest, 'noticesSha256': notices_digest, 'abis': list(ABIS),
            'verifiedSplits': list(sorted(splits)),
            'embeddedSourceRevision': source_revision,
        }
        if expected_locales:
            report['baseNativeLocales'] = verify_packaged_locales(base, aapt, expected_locales)
            report['languageSplitsDisabled'] = True
    if same_native is not None:
        report['sharedNativeOutputs'] = same_native
    if apk_check.sha256_file(bundle) != source_digest:
        raise ValueError('AAB changed during verification')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--bundletool', required=True, type=Path)
    parser.add_argument('--aapt', required=True, type=Path)
    parser.add_argument('--zipalign', required=True, type=Path)
    parser.add_argument('--notices', required=True, type=Path)
    parser.add_argument('--report', required=True, type=Path)
    parser.add_argument('--expected-source-revision')
    parser.add_argument('--compare-native-apk', type=Path)
    parser.add_argument('--check-embedded', action='store_true',
                        help='Require the reviewed browser inventory and exact assets')
    args = parser.parse_args()
    if args.check_embedded:
        from android.embedded_web import WEB, verify_package
        verify_package(args.bundle, WEB / "dist", bundle=True)
    try:
        report = verify(args.bundle, args.bundletool, args.aapt, args.zipalign, args.notices,
                        args.expected_source_revision, args.compare_native_apk)
        with args.report.open('x', encoding='utf-8') as destination:
            json.dump(report, destination, indent=2)
            destination.write('\n')
    except (BadZipFile, KeyError, OSError, UnicodeError, ValueError) as error:
        parser.exit(1, f'AAB rehearsal failed: {error}\n')
    print('Unsigned ordinary AAB and disposable split alignment verified.')


if __name__ == '__main__':
    sys.exit(main())
