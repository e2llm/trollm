#!/usr/bin/env python3
"""Check the extra R8 and native evidence of the unsigned ordinary APK and AAB.

Run after check-android-apk.py and check_store_bundle.py on the same pair.
Retain mapping and stripped symbol tables privately. Never authorize a release.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_store_bundle import ABIS, apk_check, compare_packaged_native, verify_original

MAPPING = 'BUNDLE-METADATA/com.android.tools.build.obfuscation/proguard.map'
SYMBOLS = 'BUNDLE-METADATA/com.android.tools.build.debugsymbols/'
MAX_DEX = 32 * 1024 * 1024
MAX_MAPPING = 128 * 1024 * 1024
MAX_LIBRARY = 256 * 1024 * 1024
BRIDGE = 'libtrollm_uniffi.so'
# AGP 8.10.1 contains its own R8. Use that exact compiler's Retrace offline.
BUILDER = 'caches/modules-2/files-2.1/com.android.tools.build/builder/8.10.1'
BUILDER_SHA256 = 'b15ca05ef1d85fb2d69a7dae912ab93548b1cb6d7d1f190626a235694fa77bb4'
COMPILER = '8.10.24'
REQUIRED_DEX_NAMES = {
    b'Lcom/sun/jna/Native;', b'Luniffi/trollm_uniffi/UniffiLib;', b'Luniffi/trollm_uniffi/RustBuffer;',
    b'uniffi_trollm_uniffi_fn_method_trollmruntime_start_summary_benchmark',
}


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def member(z, name, limit):
    require(0 < z.getinfo(name).file_size <= limit, f'Invalid size of {name}')
    return z.read(name)


def mapping_id(data):
    require(0 < len(data) <= MAX_MAPPING and data.startswith(b'# compiler: R8\n'),
            'Expected an R8 mapping')
    ids = re.findall(rb'^# pg_map_id: ([a-f0-9]{7,64})$', data, re.MULTILINE)
    markers = list(re.finditer(rb'^# pg_map_hash: SHA-256 ([a-f0-9]{64})\n', data, re.MULTILINE))
    require(len(ids) == len(markers) == 1, 'Missing or duplicate R8 mapping identity')
    manifest = markers[0]
    actual = digest(memoryview(data)[manifest.end():])
    require(actual == manifest[1].decode() and actual.startswith(ids[0].decode()), 'R8 mapping hash mismatch')
    require(any(m[1] != m[2] for m in re.finditer(rb'^(\S+) -> (\S+):$', data, re.MULTILINE)),
            'No renamed classes in R8 mapping')
    return ids[0].decode()


def dex_identity(z, prefix, expected_id):
    rows = {}
    seen = set()
    missing = REQUIRED_DEX_NAMES.copy()
    for info in z.infolist():
        name = info.filename.removeprefix(prefix)
        if not name.endswith('.dex'):
            continue
        require(re.fullmatch(r'classes(?:[2-9]|[1-9][0-9]+)?\.dex', name) and
                info.filename == prefix + name and name not in rows, 'Unexpected DEX layout')
        raw = member(z, info.filename, MAX_DEX)
        require(raw.startswith(b'dex\n'), 'Invalid DEX header')
        rows[name] = (len(raw), digest(raw))
        missing = {value for value in missing if value + b'\0' not in raw}
        for marker in re.finditer(rb'~~R8(\{[^\x00\n]{1,4096}\})\x00', raw):
            fields = json.loads(marker[1])
            require(fields.get('backend') == 'dex' and fields.get('compilation-mode') == 'release'
                    and fields.get('version') == COMPILER and fields.get('min-api') == 33,
                    'Unexpected R8 compiler, target or mode')
            seen.add(fields.get('pg-map-id'))
    require(not missing, 'Missing JNA or generated UniFFI names in optimized DEX')
    require('classes.dex' in rows and seen == {expected_id}, 'DEX does not identify the reviewed R8 mapping')
    return rows


def verify_code(apk, bundle, mapping):
    require(mapping.is_file() and not mapping.is_symlink() and mapping.stat().st_size <= MAX_MAPPING,
            'Invalid retained mapping')
    data = mapping.read_bytes()
    pin = mapping_id(data)
    with ZipFile(apk) as direct, ZipFile(bundle) as store:
        for package in (direct, store):
            require(len(package.namelist()) == len(set(package.namelist())), 'Duplicate package member')
        require(not any(name.startswith('BUNDLE-METADATA/') or name.endswith(('.so.sym', '.so.dbg'))
                        or name.split('/')[-1] in ('mapping.txt', 'proguard.map') for name in direct.namelist()),
                'The APK contains private build metadata')
        require(member(store, MAPPING, MAX_MAPPING) == data, 'AAB mapping differs from APK mapping')
        dex = dex_identity(direct, '', pin)
        require(dex == dex_identity(store, 'base/dex/', pin), 'Different APK and AAB DEX bytes')
    return data, {'mapId': pin, 'mappingSha256': digest(data),
                  'dexSha256': {k: v[1] for k, v in sorted(dex.items())},
                  'uncompressedDexBytes': sum(v[0] for v in dex.values())}


def application_frame(data):
    """Choose a renamed application frame with a definite source line."""
    owner = None
    for line in io.BytesIO(data):
        if not line.startswith((b' ', b'#')):
            owner = re.fullmatch(rb'(com\.trollm\.app\.[a-zA-Z0-9_.]+) -> ([a-zA-Z0-9_.]+):\n', line)
        if not owner or owner[1] == owner[2]:
            continue
        method = re.fullmatch(
            rb' +([1-9]\d*):\d+:\S+ ([a-zA-Z_]\w{2,})\([^)]*\):([1-9]\d*):\d+ -> (\w+)\n', line)
        if method and method[2] != method[4]:
            obfuscated = owner[2] + b'.' + method[4] + b'(SourceFile:' + method[1] + b')'
            return obfuscated, owner[1] + b'.' + method[2], method[3]
    raise ValueError('No mapped application method with a source line')


def check_retrace(mapping, data, gradle_home, work):
    jars = list((gradle_home / BUILDER).glob('*/builder-8.10.1.jar'))
    require(len(jars) == 1 and jars[0].is_file() and not jars[0].is_symlink()
            and apk_check.sha256_file(jars[0]) == BUILDER_SHA256,
            'Missing or unexpected Android Gradle plugin builder JAR')
    require(re.findall(rb'^# compiler_version: (\S+)$', data, re.MULTILINE) == [COMPILER.encode()],
            'The mapping compiler differs from the reviewed Retrace version')
    frame, expected, line = application_frame(data)
    trace = work / 'stack.txt'
    trace.write_bytes(b'    at ' + frame + b'\n')
    recovered = apk_check.run_tool(['java', '-Xmx1g', '-cp', jars[0], 'com.android.tools.r8.retrace.Retrace',
                                    mapping, trace], 'Retrace application stack check')
    require(re.search(rb'(?m)^\s*at ' + re.escape(expected) + rb'\([^():\r\n]+:' + line + rb'\)\s*$',
                      recovered.encode()), 'Retrace did not restore the application method and line')
    return {'compiler': COMPILER, 'builderSha256': BUILDER_SHA256,
            'frameSha256': digest(frame), 'restoredSha256': digest(expected + b':' + line)}


def check_native_input(source, bundled, packaged, readelf, abi):
    """Pair the actual pre-strip input with the AAB's SYMBOL_TABLE entry."""
    require(source.is_file() and not source.is_symlink() and 0 < source.stat().st_size <= MAX_LIBRARY,
            'Missing or invalid ordinary native input')
    original_id, original, delta = apk_check.read_native_elf(readelf, source, abi)
    bundle_id, symbols, bundle_delta = apk_check.read_native_elf(readelf, bundled, abi)
    require(re.fullmatch('[a-f0-9]{40}', original_id) and (original_id, delta) == (bundle_id, bundle_delta)
            and '.symtab' in original and '.symtab' in symbols,
            'Original and bundled symbol table identities differ')
    require(not any(name.startswith(('.debug', '.zdebug', '.gnu_debug')) for name in symbols),
            'The AAB must retain symbol tables without debug sections')
    apk_check.check_executable_bytes(source, original, bundled, symbols)
    imports = apk_check.run_tool([readelf, '-W', '--dyn-syms', packaged], 'Ordinary native import inspection')
    require(not re.search(r'\bATrace_\w+', imports), 'Ordinary library contains diagnostic ATrace imports')
    return original_id


def check_symbolization(archive, abi, source, ndk_bin, work):
    """Recover a local function from the retained, sanitized archive alone.

    Pick an interior instruction address from the pre-strip table. The low
    bit of an ARM Thumb function pointer is a mode flag, not part of its PC.
    """
    image = work / 'symbol-image.so'
    with ZipFile(archive) as private:
        image.write_bytes(member(private, f'lib/{abi}/{BRIDGE}', MAX_LIBRARY))
    table = apk_check.run_tool([ndk_bin / 'llvm-readelf', '-W', '-s', source], 'Original function symbols')
    candidates = {}
    for row in re.finditer(r'^\s*\d+:\s+([0-9a-f]+)\s+(\d+)\s+FUNC\s+LOCAL\s+\S+\s+\d+\s+(\S+)\s*$',
                           table, re.MULTILINE):
        if int(row[2]) < 8:
            continue
        address = int(row[1], 16)
        if abi == 'armeabi-v7a':
            address &= ~1
        candidates.setdefault(hex(address + 4), row[3])
        if len(candidates) == 32:
            break
    require(candidates, 'No usable local function for symbolization')
    lookup = apk_check.run_tool([ndk_bin / 'llvm-addr2line', '-f', '-e', image, *candidates],
                                'Native companion address lookup')
    lines = [line for line in lookup.splitlines() if line]
    require(len(lines) == 2 * len(candidates), 'Unexpected native symbolizer output')
    for (pc, expected), recovered in zip(candidates.items(), lines[::2]):
        if expected == recovered and recovered not in ('?', '??'):
            return {'pc': pc, 'functionSha256': digest(expected.encode())}
    raise ValueError('The private symbol companion did not resolve a known local function')


def verify(apk, bundle, mapping, revision, ndk_bin, output, native_root, gradle_home):
    require(not output.exists() and not output.is_symlink(), 'Select a new private output directory')
    apk_hash = apk_check.sha256_file(apk)
    aab_hash = apk_check.sha256_file(bundle)
    verify_original(bundle)
    libraries = compare_packaged_native(apk, bundle)
    apk_check.verify_source_revision(apk, revision)
    apk_check.verify_source_revision(bundle, revision, dex_prefix='base/dex/')
    data, code = verify_code(apk, bundle, mapping)
    with TemporaryDirectory(dir=output.parent) as directory, ZipFile(bundle) as store, ZipFile(apk) as direct:
        work = Path(directory)
        staged = work / 'proof'
        staged.mkdir(mode=0o700)
        (staged / 'mapping.txt').write_bytes(data)
        (staged / 'mapping.txt').chmod(0o600)
        code['retrace'] = check_retrace(staged / 'mapping.txt', data, gradle_home, work)
        bridges = {}
        for abi in ABIS:
            source = native_root / abi / BRIDGE
            bundled = work / 'input.sym'
            bundled.write_bytes(member(store, f'{SYMBOLS}{abi}/{BRIDGE}.sym', MAX_LIBRARY))
            packaged = work / 'packaged.so'
            packaged.write_bytes(member(direct, f'lib/{abi}/{BRIDGE}', MAX_LIBRARY))
            build_id = check_native_input(source, bundled, packaged, ndk_bin / 'llvm-readelf', abi)
            archive = staged / f'bridge-{abi}.zip'
            result = apk_check.bridge_symbols(apk, apk_hash, bundled, archive, ndk_bin, abi, diagnostic=False)
            require(result['elfBuildId'] == build_id, 'The retained archive differs from the original bridge')
            symbolization = check_symbolization(archive, abi, source, ndk_bin, work)
            bridges[abi] = {**result, 'bundleSymbolSha256': apk_check.sha256_file(bundled),
                            'symbolization': symbolization}
        require(len({row['elfBuildId'] for row in bridges.values()}) == len(ABIS),
                'Duplicate bridge build IDs')
        require(apk_hash == apk_check.sha256_file(apk) and aab_hash == apk_check.sha256_file(bundle),
                'Packaging inputs changed during verification')
        report = {'format': 'trollm.ordinary-optimization.v2',
                  'sourceCommit': revision, 'apkSha256': apk_hash, 'aabSha256': aab_hash,
                  'matchedLibraries': libraries, 'code': code, 'bridges': bridges}
        (staged / 'result.json').write_text(json.dumps(report, sort_keys=True, indent=2)+'\n', encoding='utf-8')
        staged.rename(output)
        return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ('apk', 'bundle', 'mapping', 'ndk-bin', 'output', 'native-root', 'gradle-home'):
        cli.add_argument('--' + name, required=True, type=Path)
    cli.add_argument('--source-revision', required=True)
    args = cli.parse_args()
    os.umask(0o077)
    try:
        report = verify(args.apk, args.bundle, args.mapping, args.source_revision, args.ndk_bin, args.output,
                        args.native_root, args.gradle_home)
    except (OSError, KeyError, BadZipFile, TypeError, ValueError) as error:
        cli.exit(1, f'Optimization verification failed: {error}\n')
    print('Verified R8 retrace and', len(report['bridges']), 'native companions,',
          report['code']['uncompressedDexBytes'], 'uncompressed DEX bytes.')


if __name__ == '__main__':
    main()
