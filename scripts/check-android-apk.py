#!/usr/bin/env python3
"""Validate Android APK packaging, release identity and explicit signing rotation policy."""
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
from release_version import read_version

ABIS = ('arm64-v8a', 'armeabi-v7a', 'x86_64')
ELF_ARCHITECTURES = {'arm64-v8a': (2, 183), 'armeabi-v7a': (1, 40), 'x86_64': (2, 62)}
LIBRARIES = ('libtrollm_uniffi.so', 'libjnidispatch.so')
# This message belongs to the guarded native loader, independently of the Rust and Kotlin flags.
BITNET_NATIVE_MARKER = b'the BitNet pilot requires the official single-file 2B4T I2_S profile'

DIAGNOSTIC_APPLICATION_ID = 'com.trollm.app.diagnostic.rc'
DIAGNOSTIC_APPLICATION_LABEL = 'trollm Diagnostics RC'
ORDINARY_APPLICATION_ID = 'com.trollm.app'
# Public production certificate, independently pinned in the ordinary CI lane.
# The original anchor remains fixed when a successor is authorized. A changed
# active pin must be accompanied by an independently approved exact history.
ORDINARY_ORIGINAL_CERTIFICATE_SHA256 = 'e34115258267beec63ff83eaf2b8cb51767a3f3b71f42cfcd3570c99ce2dc7a8'
ORDINARY_CERTIFICATE_SHA256 = '7e18b102c917baffc27293813c2759e9eb48f69c25b8ef3d7297ca0afd2ea97b'
HANDSET_PREVIEW_CERTIFICATE_SHA256 = '9876bcaaee2ed2cf792f15f2b7f98dd45277fbddd9e1bc07eea9b5a32669e233'
DIAGNOSTIC_ABI = 'arm64-v8a'
DIAGNOSTIC_LIBRARY = f'lib/{DIAGNOSTIC_ABI}/libtrollm_uniffi.so'
ANDROID_TRACE_IMPORTS = {'ATrace_isEnabled', 'ATrace_beginSection', 'ATrace_endSection'}


def run_tool(command, name, *, base_env=None, **environment):
    try:
        result = subprocess.run([str(part) for part in command], capture_output=True, text=True,
                                timeout=60, env=dict(os.environ if base_env is None else base_env,
                                                     LC_ALL='C', **environment))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f'{name} could not run') from error
    if result.returncode:
        raise ValueError(f'{name} failed (exit {result.returncode})')
    return result.stdout


def contains_native_marker(stream, marker):
    tail = b''
    for chunk in iter(lambda: stream.read(64 * 1024), b''):
        data = tail + chunk
        if marker in data:
            return True
        tail = data[-(len(marker) - 1):]
    return False


def validate_release_profileability(xmltree, diagnostic):
    # aapt prints the binary XML in tree order, with indentation for its hierarchy.
    elements = []
    applications = []
    profiles = []
    for line in xmltree.splitlines():
        element = re.fullmatch(r'( *)E: (\S+)(?: \(line=\d+\))?', line)
        if element:
            indent, name = element.groups()
            while elements and elements[-1][0] >= len(indent):
                elements.pop()
            path = tuple(item[1] for item in elements) + (name,)
            attributes = {}
            elements.append((len(indent), name, attributes))
            if path == ('manifest', 'application'):
                applications.append(attributes)
            elif path == ('manifest', 'application', 'profileable'):
                profiles.append(attributes)
        elif line.lstrip().startswith('A: ') and elements:
            attribute = re.fullmatch(r' +A: [^ (]+\((0x[\da-f]+)\)=(.*)', line)
            if attribute:
                resource_id, value = attribute.groups()
                elements[-1][2].setdefault(resource_id, []).append(value)

    def flag(attributes, resource_id, default):
        if resource_id not in attributes:
            return default
        values = attributes[resource_id]
        if len(values) != 1 or not re.fullmatch(r'\(type 0x12\)0x[\da-f]+', values[0]):
            raise ValueError('Release manifest profiling and debug attributes must be literal booleans')
        return int(values[0].rsplit('0x', 1)[1], 16) != 0

    if len(applications) != 1 or len(profiles) > 1:
        raise ValueError('Release manifest has invalid application or profileable elements')
    if flag(applications[0], '0x0101000f', False):  # android:debuggable
        raise ValueError('Release APK must not be debuggable')
    if flag(applications[0], '0x01010272', False):  # android:testOnly
        raise ValueError('Handset-installable APK must not require a test-only install')
    profile = profiles[0] if profiles else {}
    shell = flag(profile, '0x01010594', False)  # android:shell
    enabled = flag(profile, '0x0101000e', True)  # android:enabled
    if diagnostic and not (shell and enabled):
        raise ValueError('Diagnostic APK must allow shell profiling')
    if not diagnostic and shell:
        raise ValueError('Ordinary release APK must not allow shell profiling')
    return shell


def validate_release_manifest(apk, aapt, identity, diagnostic, *, tool_env=None, ordinary_product=False,
                              expected_target_sdk=None, handset_preview=False):
    if not aapt:
        raise ValueError('Release requires aapt')
    application_id = DIAGNOSTIC_APPLICATION_ID if diagnostic else ORDINARY_APPLICATION_ID
    if handset_preview:
        if diagnostic or ordinary_product:
            raise ValueError('The handset preview has a separate package identity')
        application_id = 'com.trollm.app.preview'
    badging = run_tool([aapt, 'dump', 'badging', apk], 'Release manifest badging validation', base_env=tool_env)
    package = next((line for line in badging.splitlines() if line.startswith('package: ')), '')
    attributes = dict(re.findall(r"([A-Za-z]+)='([^']*)'", package))
    if (attributes.get('name') != application_id
            or attributes.get('versionCode') != str(identity['versionCode'])
            or attributes.get('versionName') != identity['versionName']):
        raise ValueError(f'Release package/version does not match {application_id} {identity}')
    if diagnostic and "sdkVersion:'33'" not in badging.splitlines():
        raise ValueError('Diagnostic APK requires Android API 33 minimum')
    if diagnostic and f"application-label:'{DIAGNOSTIC_APPLICATION_LABEL}'" not in badging.splitlines():
        raise ValueError(f'Diagnostic APK requires launcher label {DIAGNOSTIC_APPLICATION_LABEL}')
    if ordinary_product and not {"sdkVersion:'33'", "application-label:'trollm'"} <= set(badging.splitlines()):
        raise ValueError('Ordinary product APK requires Android API 33 minimum and launcher label trollm')
    if handset_preview and "application-label:'trollm Preview'" not in badging.splitlines():
        raise ValueError('Handset preview requires launcher label trollm Preview')
    if expected_target_sdk is not None and not {
        "sdkVersion:'33'", f"targetSdkVersion:'{expected_target_sdk}'",
    } <= set(badging.splitlines()):
        raise ValueError(f'Release APK must have minimum API 33 and target API {expected_target_sdk}')
    if any(line.strip() == 'application-debuggable' for line in badging.splitlines()):
        raise ValueError('Release APK must not be debuggable')
    xmltree = run_tool([aapt, 'dump', 'xmltree', apk, 'AndroidManifest.xml'],
                       'Release binary manifest validation', base_env=tool_env)
    # The legacy AndroidX fallback is unused at minSdk 33. Re-declaring it
    # with the successor certificate blocks an otherwise valid in-place
    # upgrade when the old signer retains installed data only.
    if identity['versionCode'] >= 94 and application_id + '.DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION' in xmltree:
        raise ValueError('Obsolete AndroidX receiver permission in the packaged manifest blocks signing rotation')
    shell_profileable = validate_release_profileability(xmltree, diagnostic)
    return {'applicationId': attributes['name'], 'versionCode': int(attributes['versionCode']),
            'versionName': attributes['versionName'],
            'debuggable': False, 'shellProfileable': shell_profileable}


SIGNING_CAPABILITIES = {
    'installed data': 'installedData',
    'shared UID': 'sharedUid',
    'permission': 'permission',
    'rollback': 'rollback',
    'auth': 'auth',
}
MAX_ANDROID_SDK = 2**31 - 1
ORDINARY_MIN_SDK = 33
ROTATION_PROBE_SDKS = (24, 28, 32, 33, 34, 35, 36)

# The 2.5.0 successor signs for every supported Android release. The older
# interval exercises compatibility signatures, not a lower installation floor.
ORDINARY_ROTATION_POLICY = {
    'schemaVersion': 1,
    'history': [
        {'certificateSha256': ORDINARY_ORIGINAL_CERTIFICATE_SHA256,
         'capabilities': dict(installedData=True, sharedUid=False, permission=False, rollback=False, auth=False)},
        {'certificateSha256': ORDINARY_CERTIFICATE_SHA256,
         'capabilities': dict(installedData=True, sharedUid=True, permission=True, rollback=False, auth=True)},
    ],
    'sdkSigners': [
        {'minSdk': 24, 'maxSdk': 32, 'certificateSha256': ORDINARY_ORIGINAL_CERTIFICATE_SHA256},
        {'minSdk': 33, 'maxSdk': MAX_ANDROID_SDK, 'certificateSha256': ORDINARY_CERTIFICATE_SHA256},
    ],
}


def _sha256(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _require_keys(value, keys, location):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError(f'Invalid rotation policy fields in {location}')


def validate_rotation_policy(policy, expected_signer):
    """Validate an explicit certificate history and a contiguous signer SDK schedule."""
    _require_keys(policy, ('schemaVersion', 'history', 'sdkSigners'), 'root')
    if type(policy['schemaVersion']) is not int or policy['schemaVersion'] != 1:
        raise ValueError('Unsupported signing rotation policy version')
    history = policy['history']
    if not isinstance(history, list) or not 2 <= len(history) <= 16:
        raise ValueError('Rotation policy requires an ordered certificate history')
    digests = []
    for entry in history:
        _require_keys(entry, ('certificateSha256', 'capabilities'), 'history')
        digest = entry['certificateSha256']
        if not _sha256(digest) or digest in digests:
            raise ValueError('Rotation policy contains an invalid or repeated certificate')
        digests.append(digest)
        capabilities = entry['capabilities']
        _require_keys(capabilities, SIGNING_CAPABILITIES.values(), 'capabilities')
        if any(type(value) is not bool for value in capabilities.values()):
            raise ValueError('Signing history capabilities must be explicit booleans')
    if digests[-1] != expected_signer:
        raise ValueError('Rotation policy current signer differs from the expected certificate')
    if any(not entry['capabilities']['installedData'] or entry['capabilities']['rollback']
           for entry in history[:-1]):
        raise ValueError('Previous signing certificates require installed-data continuity and no rollback')
    schedule = policy['sdkSigners']
    if not isinstance(schedule, list) or not 1 <= len(schedule) <= 16:
        raise ValueError('Rotation policy requires a signer SDK schedule')
    previous_max = 23
    previous_index = -1
    for entry in schedule:
        _require_keys(entry, ('minSdk', 'maxSdk', 'certificateSha256'), 'SDK signer')
        first, last, digest = entry['minSdk'], entry['maxSdk'], entry['certificateSha256']
        if (type(first) is not int or type(last) is not int or first != previous_max + 1
                or not first <= last <= MAX_ANDROID_SDK or digest not in digests):
            raise ValueError('Rotation signer SDK schedule is not contiguous or contains an unknown signer')
        index = digests.index(digest)
        if index <= previous_index:
            raise ValueError('Rotation signer SDK schedule must follow the ordered history')
        if last >= ORDINARY_MIN_SDK and digest != expected_signer:
            raise ValueError('Every supported Android SDK must use the intended current signer')
        previous_max, previous_index = last, index
    if previous_max != MAX_ANDROID_SDK or schedule[-1]['certificateSha256'] != expected_signer:
        raise ValueError('Rotation signer SDK schedule must cover the full verification range')
    return policy


def load_rotation_policy(path, expected_signer):
    """Read the exact reviewed policy, rejecting duplicate JSON keys."""
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f'Duplicate rotation policy key {key}')
            result[key] = value
        return result
    if not path.is_file():
        raise ValueError('Rotation policy must be a regular file')
    with path.open('rb') as stream:
        data = stream.read(16 * 1024 + 1)
    if not 0 < len(data) <= 16 * 1024:
        raise ValueError('Rotation policy is missing or exceeds the size bound')
    return validate_rotation_policy(json.loads(data, object_pairs_hook=unique), expected_signer)


def ordinary_certificates():
    """Exclude all project signers, including retired identities, from other variants."""
    pins = {ORDINARY_ORIGINAL_CERTIFICATE_SHA256, ORDINARY_CERTIFICATE_SHA256}
    if ORDINARY_ROTATION_POLICY is not None:
        policy = validate_rotation_policy(ORDINARY_ROTATION_POLICY, ORDINARY_CERTIFICATE_SHA256)
        pins.update(entry['certificateSha256'] for entry in policy['history'])
    return pins


def _verified_scheme(report, scheme):
    rows = [line for line in report.splitlines()
            if line.startswith(f'Verified using v{scheme} scheme (')]
    return len(rows) == 1 and rows[0].endswith(': true')


def _signer_records(report):
    """Accept numbered or SDK-range signer labels from the pinned SDK tool."""
    numbered = []
    ranged = []
    for line in report.splitlines():
        if not line.startswith('Signer ') or 'certificate SHA-256 digest:' not in line:
            continue
        plain = re.fullmatch(r'Signer #(\d+) certificate SHA-256 digest: ([a-fA-F0-9]{64})', line)
        interval = re.fullmatch(
            r'Signer \(minSdkVersion=(\d+), maxSdkVersion=(\d+)\) certificate SHA-256 digest: ([a-fA-F0-9]{64})',
            line)
        if plain:
            numbered.append((int(plain[1]), plain[2].lower()))
        elif interval:
            ranged.append({'minSdk': int(interval[1]), 'maxSdk': int(interval[2]),
                           'certificateSha256': interval[3].lower()})
        else:
            raise ValueError('Unrecognized APK certificate signer label')
    counts = re.findall(r'^Number of signers: (\d+)$', report, re.MULTILINE)
    if counts != ['1'] or (numbered and ranged):
        raise ValueError('Rotation verification requires a single active signer per Android SDK')
    if numbered:
        if len(numbered) != 1 or numbered[0][0] != 1:
            raise ValueError('Unexpected numbered APK signer set')
        return numbered[0][1], []
    if not ranged:
        raise ValueError('No APK signing certificates reported')
    ranged.sort(key=lambda entry: entry['minSdk'])
    if (any(not 24 <= entry['minSdk'] <= entry['maxSdk'] <= MAX_ANDROID_SDK for entry in ranged)
            or len({entry['certificateSha256'] for entry in ranged}) != len(ranged)
            or any(left['maxSdk'] >= right['minSdk'] for left, right in zip(ranged, ranged[1:]))):
        raise ValueError('APK has duplicate or overlapping SDK signer labels')
    return None, ranged


def _validate_signer_report(report, schedule, expected_signer, first, last, *, full=False):
    single, ranged = _signer_records(report)
    if single is not None:
        if single != expected_signer:
            raise ValueError(f'APK signing certificate does not match the intended signer for API {first}-{last}')
        return
    # The SDK may print other signer intervals even during a single-API check.
    # Every reported interval must match the explicit policy, and one expected
    # signer must cover the range being checked.
    if any(entry not in schedule for entry in ranged) or (full and ranged != schedule):
        raise ValueError('APK SDK signer labels do not match the expected rotation schedule')
    if full:
        if ranged[-1]['certificateSha256'] != expected_signer:
            raise ValueError('APK current SDK signer differs from the rotation policy')
    elif not any(entry['minSdk'] <= first <= last <= entry['maxSdk']
                 and entry['certificateSha256'] == expected_signer for entry in ranged):
        raise ValueError(f'APK signing certificate does not cover the intended API range {first}-{last}')


def _parse_lineage(report):
    history = []
    current = None
    for line in report.splitlines():
        if line.startswith('Signer ') and 'certificate SHA-256 digest:' in line:
            match = re.fullmatch(r'Signer #(\d+) in lineage certificate SHA-256 digest: ([a-fA-F0-9]{64})', line)
            if not match or int(match[1]) != len(history) + 1:
                raise ValueError('Invalid ordered signing lineage certificate label')
            current = {'certificateSha256': match[2].lower(), 'capabilities': {}}
            history.append(current)
        elif line.startswith('Has '):
            match = re.fullmatch(r'Has (installed data|shared UID|permission|rollback|auth) capability *: (true|false)', line)
            if not match or current is None:
                raise ValueError('Unknown or misplaced signing lineage capability')
            name = SIGNING_CAPABILITIES[match[1]]
            if name in current['capabilities']:
                raise ValueError('Duplicate signing lineage capability')
            current['capabilities'][name] = match[2] == 'true'
    if not history or any(set(entry['capabilities']) != set(SIGNING_CAPABILITIES.values()) for entry in history):
        raise ValueError('Signing lineage or exact capabilities are missing')
    return history


def validate_rotated_release_signature(apk, apksigner, expected_signer, policy, *, tool_env=None):
    """Verify APK signatures, the ordered proof of rotation and all expected SDK identities."""
    if not apksigner or not _sha256(expected_signer):
        raise ValueError('Rotation verification requires apksigner and the current signing certificate')
    policy = validate_rotation_policy(policy, expected_signer)

    def verify(first, last=None):
        bounds = ['--min-sdk-version', str(first)]
        if last is not None:
            bounds += ['--max-sdk-version', str(last)]
        return run_tool([apksigner, 'verify', '--verbose', '--print-certs', *bounds, apk],
                        'Rotated APK signature validation', JAVA_TOOL_OPTIONS='-Xmx256m', base_env=tool_env)

    # Force an exercised v2 and v3 range. Restricting verification to the actual
    # API 33 install floor would allow a v3-only APK to pass silently.
    full = verify(24)
    if not (_verified_scheme(full, '2') and _verified_scheme(full, '3')):
        raise ValueError('Rotated release APK requires verified v2 and v3 signatures')
    schedule = policy['sdkSigners']
    if schedule[-1]['minSdk'] >= 33 and not _verified_scheme(full, '3.1'):
        raise ValueError('Rotation at API 33 or later requires a verified v3.1 signature')
    _validate_signer_report(full, schedule, expected_signer, 24, MAX_ANDROID_SDK, full=True)
    for entry in schedule:
        first, last = entry['minSdk'], entry['maxSdk']
        report = verify(first, last)
        if ((first <= 27 and not _verified_scheme(report, '2'))
                or (last >= 28 and not _verified_scheme(report, '3'))):
            raise ValueError(f'Rotated APK signature scheme missing for API {first}-{last}')
        _validate_signer_report(report, schedule, entry['certificateSha256'], first, last)
    platform_signers = {}
    for sdk in ROTATION_PROBE_SDKS:
        report = verify(sdk, sdk)
        if not _verified_scheme(report, '2' if sdk < 28 else '3'):
            raise ValueError(f'Rotated APK signature scheme missing for API {sdk}')
        expected = next(entry['certificateSha256'] for entry in schedule
                        if entry['minSdk'] <= sdk <= entry['maxSdk'])
        _validate_signer_report(report, schedule, expected, sdk, sdk)
        platform_signers[str(sdk)] = expected

    # apksigner verified the signed data and proof-of-rotation before we inspect
    # the independently expected certificate order and capability attributes.
    history = run_tool([apksigner, 'lineage', '--in', apk, '--print-certs'],
                       'Rotated APK proof-of-rotation inspection',
                       JAVA_TOOL_OPTIONS='-Xmx256m', base_env=tool_env)
    actual = _parse_lineage(history)
    if actual != policy['history']:
        raise ValueError('APK signing lineage or capabilities differ from the expected rotation history')
    return {'certificateSha256': expected_signer, 'signingHistory': actual,
            'sdkSigners': schedule, 'verifiedPlatformSigners': platform_signers,
            'verifiedSignatureSchemes': {'v2': True, 'v3': True, 'v3.1': _verified_scheme(full, '3.1')}}


def _require_no_signing_lineage(apk, apksigner, *, tool_env=None):
    """The current unrotated project identity has no expected proof of rotation."""
    try:
        result = subprocess.run([str(apksigner), 'lineage', '--in', str(apk), '--print-certs'],
                                capture_output=True, text=True, timeout=60,
                                env=dict(os.environ if tool_env is None else tool_env,
                                         LC_ALL='C', JAVA_TOOL_OPTIONS='-Xmx256m'))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError('Could not establish absence of signing lineage') from error
    # The pinned Build Tools 36 command reports this exact absence result for an
    # already signature-verified plain APK. Successful inspection means a chain
    # exists and must be explicitly authorized; any other failure is ambiguous.
    messages = [line for line in (result.stdout + result.stderr).splitlines()
                if line != 'Picked up JAVA_TOOL_OPTIONS: -Xmx256m']
    if (result.returncode != 1 or
            messages != ['The provided APK does not contain a valid lineage.']):
        raise ValueError('Unexpected signing lineage or unconfirmed absence of lineage')


def validate_project_ordinary_signature(apk, apksigner, expected_signer, *, tool_env=None):
    """The project release lane uses maintained public pins, never operator-selected new identities."""
    if expected_signer != ORDINARY_CERTIFICATE_SHA256:
        raise ValueError('Ordinary APK requires the independently pinned project signing certificate')
    if ORDINARY_ROTATION_POLICY is None:
        if ORDINARY_CERTIFICATE_SHA256 != ORDINARY_ORIGINAL_CERTIFICATE_SHA256:
            raise ValueError('Changed ordinary signer requires an approved exact rotation history')
        signer = validate_release_signature(apk, apksigner, expected_signer, require_v2_v3=True, tool_env=tool_env)
        _require_no_signing_lineage(apk, apksigner, tool_env=tool_env)
        return {'certificateSha256': signer, 'signingHistory': [],
                'verifiedSignatureSchemes': {'v2': True, 'v3': True}}
    policy = validate_rotation_policy(ORDINARY_ROTATION_POLICY, expected_signer)
    if policy['history'][0]['certificateSha256'] != ORDINARY_ORIGINAL_CERTIFICATE_SHA256:
        raise ValueError('Approved ordinary signing history must begin with the original project certificate')
    return validate_rotated_release_signature(apk, apksigner, expected_signer, policy, tool_env=tool_env)


def validate_release_signature(apk, apksigner, expected_signer, *, require_v2_v3=False, tool_env=None):
    if not expected_signer or not re.fullmatch('[a-f0-9]{64}', expected_signer):
        raise ValueError('Release requires an expected SHA256 signing certificate')
    if not apksigner:
        raise ValueError('Release requires apksigner')
    # Android 7 through 8 exercise v2. An API-33-only verification can skip it.
    schemes = ['--min-sdk-version', '24'] if require_v2_v3 else []
    certificates = run_tool([apksigner, 'verify', '--verbose', '--print-certs', *schemes, apk],
                            'Release signature validation', JAVA_TOOL_OPTIONS='-Xmx256m', base_env=tool_env)
    signers = re.findall(r'^Signer #(\d+) certificate SHA-256 digest: ([a-fA-F0-9]{64})$',
                         certificates, re.MULTILINE)
    counts = re.findall(r'^Number of signers: (\d+)$', certificates, re.MULTILINE)
    if (len(signers) != 1 or signers[0][0] != '1' or signers[0][1].lower() != expected_signer
            or (counts and counts != ['1'])):
        raise ValueError('Release APK signing certificate does not match the project identity')
    if require_v2_v3 and not all(_verified_scheme(certificates, str(scheme)) for scheme in (2, 3)):
        raise ValueError('Rehearsal APK requires verified v2 and v3 signatures')
    return signers[0][1].lower()


def validate_handset_preview(apk, aapt, apksigner, signer, iteration, target_sdk):
    if not 1 <= iteration <= 99 or signer != HANDSET_PREVIEW_CERTIFICATE_SHA256:
        raise ValueError('Expected a private preview iteration and the pinned handset signing certificate')
    product = read_version()
    identity = {'versionCode': product['versionCode'] * 100 + iteration,
                'versionName': f"{product['versionName']}-preview.{iteration}"}
    info = validate_release_manifest(apk, aapt, identity, False, handset_preview=True,
                                     expected_target_sdk=target_sdk)
    info['targetSdk'] = target_sdk
    info['certificateSha256'] = validate_release_signature(apk, apksigner, signer, require_v2_v3=True)
    info['signingIdentity'] = 'private-handset-preview'
    return info


def validate_unsigned_apk(apk):
    with ZipFile(apk) as archive, apk.open('rb') as raw:
        if archive.start_dir >= 16:
            raw.seek(archive.start_dir - 16)
            if raw.read(16) == b'APK Sig Block 42':
                raise ValueError('Unsigned Android archive contains an APK Signing Block')
        for name in archive.namelist():
            if re.fullmatch(r'META-INF/(?:[^/]+\.(?:RSA|DSA|EC|SF)|SIG-[^/]+)', name, re.I):
                raise ValueError('Unsigned Android archive contains a JAR signature entry')


def validate_release(apk, aapt, apksigner, expected_signer, diagnostic_signing=None, *,
                     ordinary_unsigned=False, expected_target_sdk=None,
                     project_ordinary_signed=False, rotation_policy=None):
    if (project_ordinary_signed or rotation_policy is not None) and (diagnostic_signing or ordinary_unsigned):
        raise ValueError('Ordinary signed rotation validation requires a signed ordinary APK')
    if project_ordinary_signed and rotation_policy is not None:
        raise ValueError('Project signing uses the maintained policy, not a supplied rehearsal policy')
    if diagnostic_signing and expected_signer in ordinary_certificates():
        raise ValueError('Diagnostic APK requires an independent signing identity')
    result = validate_release_manifest(apk, aapt, read_version(), bool(diagnostic_signing),
                                       ordinary_product=ordinary_unsigned or project_ordinary_signed or rotation_policy is not None,
                                       expected_target_sdk=expected_target_sdk)
    if expected_target_sdk is not None:
        result['targetSdk'] = expected_target_sdk
    if ordinary_unsigned:
        if expected_signer or diagnostic_signing:
            raise ValueError('Unsigned ordinary release must not specify signing inputs')
        validate_unsigned_apk(apk)
        result.update(applicationVariant='ordinary', signingIdentity='unsigned-ordinary',
                      expectedCertificateSha256=ORDINARY_CERTIFICATE_SHA256)
        return result
    if diagnostic_signing == 'unsigned':
        if expected_signer:
            raise ValueError('Unsigned diagnostic APK must not specify a certificate')
        validate_unsigned_apk(apk)
        result.update(applicationVariant='diagnostic', signingIdentity='unsigned-diagnostic')
        return result
    if project_ordinary_signed:
        result.update(validate_project_ordinary_signature(apk, apksigner, expected_signer))
        result.update(applicationVariant='ordinary', signingIdentity='pinned-ordinary')
    elif rotation_policy is not None:
        result.update(validate_rotated_release_signature(apk, apksigner, expected_signer, rotation_policy))
        result.update(applicationVariant='ordinary', signingIdentity='rotation-rehearsal')
    else:
        result['certificateSha256'] = validate_release_signature(apk, apksigner, expected_signer)
    if diagnostic_signing:
        result.update(applicationVariant='diagnostic',
                      signingIdentity='per-job-test-only' if diagnostic_signing == 'test'
                      else 'dedicated-diagnostic')
    return result


def model_engines(backend, abi):
    if backend == 'stub':
        return []
    if abi == 'armeabi-v7a':
        return ['llamaCpp']
    return ['llamaCpp', 'bitnet']


def validate(apk, backend='stub', abis=None):
    if backend not in ('stub', 'llama', 'bitnet'):
        raise ValueError('Android backend must be stub, llama or bitnet')
    default_abis = ('arm64-v8a',) if backend == 'bitnet' else ABIS
    selected = tuple(default_abis if abis is None else abis)
    if not selected or any(abi not in ABIS for abi in selected):
        raise ValueError('Select at least one supported Android ABI')
    if len(set(selected)) != len(selected):
        raise ValueError('Android ABI selections must not contain duplicates')
    if backend == 'bitnet' and any(abi not in default_abis for abi in selected):
        raise ValueError('The Android BitNet pilot supports arm64-v8a')
    selected = tuple(abi for abi in ABIS if abi in selected)
    libraries = LIBRARIES + (('libc++_shared.so',) if backend in ('llama', 'bitnet') else ())
    with ZipFile(apk) as archive:
        packaged = {parts[1] for name in archive.namelist()
                    if len(parts := name.split('/')) >= 3 and parts[0] == 'lib'}
        if packaged != set(selected):
            raise ValueError(f'APK ABI set mismatch: expected {list(selected)}, '
                             f'found {sorted(packaged)}')
        for abi in selected:
            for library in libraries:
                name = f'lib/{abi}/{library}'
                if archive.getinfo(name).file_size == 0:
                    raise ValueError(f'Empty APK native library: {name}')
                # Check the ELF identification and each bridge's compiled backend. All
                # supported Android ABIs use little-endian ELF version 1.
                with archive.open(name) as stream:
                    header = stream.read(20)
                    if library == 'libtrollm_uniffi.so':
                        has_pilot = contains_native_marker(stream, BITNET_NATIVE_MARKER)
                        expect_bitnet = 'bitnet' in model_engines(backend, abi)
                        if expect_bitnet and not has_pilot:
                            raise ValueError(f'BitNet I2_S native loader missing from {name}')
                        if not expect_bitnet and has_pilot:
                            raise ValueError(f'Unexpected BitNet I2_S native loader in {backend} package: {name}')
                elf_class, machine = ELF_ARCHITECTURES[abi]
                if (len(header) != 20 or header[:4] != b'\x7fELF'
                        or header[4] != elf_class or header[5:7] != b'\x01\x01'
                        or int.from_bytes(header[18:20], 'little') != machine):
                    raise ValueError(f'Invalid ELF architecture for {abi}: {name}')
    return selected


def validate_notices(apk, notices):
    data = notices.read_bytes()
    if not data or len(data) > 48 * 1024 * 1024:
        raise ValueError('APK notices are missing or oversized')
    digest = hashlib.sha256(data).hexdigest()
    with ZipFile(apk) as archive:
        if archive.read('assets/THIRD_PARTY_NOTICES.txt') != data:
            raise ValueError('Packaged notices differ from release notice artifact')
        manifest = json.loads(archive.read('assets/third-party-manifest.json'))
        if manifest.get('noticesSha256') != digest or not manifest.get('files'):
            raise ValueError('Packaged notice manifest does not match')
    return digest


def verify_source_revision(archive, revision, *, dex_prefix=''):
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Expected one exact embedded source revision')
    with ZipFile(archive) as file:
        for info in file.infolist():
            if not re.fullmatch(re.escape(dex_prefix) + r'classes[0-9]*\.dex', info.filename):
                continue
            if info.file_size > 32 * 1024 * 1024:
                raise ValueError('APK DEX source identity entry exceeds the verification bound')
            with file.open(info) as dex:
                if contains_native_marker(dex, revision.encode('ascii') + b'\0'):
                    return revision
    raise ValueError('Expected source revision missing from APK DEX strings')


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def read_native_elf(readelf, path, abi=DIAGNOSTIC_ABI):
    with path.open('rb') as stream:
        header = stream.read(20)
    elf_class, machine = ELF_ARCHITECTURES[abi]
    if (len(header) != 20 or header[:7] != b'\x7fELF' + bytes([elf_class, 1, 1])
            or header[16:20] != struct.pack('<HH', 3, machine)):
        architecture = 'AArch64' if abi == DIAGNOSTIC_ABI else abi
        raise ValueError(f'Native symbol pairing requires an {architecture} ELF shared object')
    output = run_tool([readelf, '-W', '-S', '-l', '-n', path], 'Native ELF inspection')
    sections = {}
    for name, kind, address, offset, size, flags in re.findall(
            r'^\s*\[\s*\d+\]\s+(\S+)\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+'
            r'([0-9a-f]+)\s+[0-9a-f]+\s+([A-Z]*)\s+\d+\s+\d+\s+\d+\s*$',
            output, re.MULTILINE):
        sections[name] = (kind, int(address, 16), int(offset, 16), int(size, 16), flags)
    build_ids = re.findall(r'\bBuild ID: ([0-9a-f]+)[ \t]*$', output, re.MULTILINE)
    if len(build_ids) != 1 or '.note.gnu.build-id' not in sections:
        raise ValueError('Expected one GNU ELF build ID')
    executable = {}
    for line in output.splitlines():
        fields = line.split()
        if len(fields) > 7 and fields[0] == 'LOAD' and 'E' in ''.join(fields[6:-1]):
            offset, address = (int(value, 16) for value in fields[1:3])
            executable[address] = address - offset
    if not executable or '.text' not in sections:
        raise ValueError('Expected native executable ELF sections and load mappings')
    return build_ids[0], sections, executable[min(executable)]


def validate_android_trace_imports(readelf, path):
    output = run_tool([readelf, '-W', '--dyn-syms', '--dynamic', path], 'Diagnostic ATrace linkage inspection')
    imported = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= 8 and fields[3:7] == ['FUNC', 'GLOBAL', 'DEFAULT', 'UND']:
            # NDK symbol versioning appends @LIBANDROID (or an API-specific version).
            imported.add(fields[7].partition('@')[0])
    missing = ANDROID_TRACE_IMPORTS - imported
    if missing:
        raise ValueError(f'Diagnostic APK is missing ATrace function imports: {", ".join(sorted(missing))}')
    if not re.search(r'\(NEEDED\)\s+Shared library: \[libandroid\.so\][ \t]*$', output, re.MULTILINE):
        raise ValueError('Diagnostic APK requires the libandroid.so dynamic dependency')


def write_symbol_image(source, output, metadata_sections):
    # Retain offsets and only copy metadata explicitly needed by symbol readers.
    # Sparse holes replace the executable contents and all ELF segment padding.
    file_size = source.stat().st_size
    with source.open('rb') as stream, output.open('wb') as dest:
        header = stream.read(64)
        if len(header) < 52 or header[4] not in (1, 2):
            raise ValueError('Native symbol ELF has malformed headers')
        wide = header[4] == 2
        if wide and len(header) != 64:
            raise ValueError('Native symbol ELF has malformed headers')
        program_offset, section_offset = struct.unpack_from(
            '<QQ' if wide else '<II', header, 32 if wide else 28)
        header_size, program_size, program_count, section_size, section_count = (
            struct.unpack_from('<HHHHH', header, 52 if wide else 40))
        expected = (64, 56, 64) if wide else (52, 32, 40)
        if (header_size, program_size, section_size) != expected:
            raise ValueError('Native symbol ELF has malformed headers')
        regions = [(0, header_size), (program_offset, program_size * program_count),
                   (section_offset, section_size * section_count)]
        regions.extend((offset, size) for _, _, offset, size, _ in metadata_sections)
        dest.truncate(file_size)
        for offset, size in regions:
            if offset + size > file_size:
                raise ValueError('Native symbol ELF metadata exceeds its file bounds')
            stream.seek(offset)
            dest.seek(offset)
            while size:
                chunk = stream.read(min(size, 1024 * 1024))
                if not chunk:
                    raise ValueError('Native symbol ELF metadata is truncated')
                dest.write(chunk)
                size -= len(chunk)


def check_executable_bytes(original, sections, packaged, packaged_sections):
    def executable(inventory):
        return {k for k, value in inventory.items() if {'X', 'A'} <= set(value[4])}

    names = executable(sections)
    if '.text' not in names or names != executable(packaged_sections):
        raise ValueError('Different executable section inventory')
    with original.open('rb') as left, packaged.open('rb') as right:
        for name in names:
            kind, address, offset, size, _ = sections[name]
            apk_kind, apk_address, apk_offset, apk_size, _ = packaged_sections[name]
            if kind != 'PROGBITS' or (kind, address, size) != (apk_kind, apk_address, apk_size):
                raise ValueError('Different executable section layout')
            left.seek(offset)
            right.seek(apk_offset)
            while size:
                length = min(size, 1024 * 1024)
                chunk = left.read(length)
                if len(chunk) != length or right.read(length) != chunk:
                    raise ValueError('Different executable section bytes')
                size -= length


def make_native_symbols(apk, apk_digest, unstripped, output, ndk_bin):
    return bridge_symbols(apk, apk_digest, unstripped, output, ndk_bin, DIAGNOSTIC_ABI, diagnostic=True)


def bridge_symbols(apk, apk_digest, unstripped, output, ndk_bin, abi, *, diagnostic):
    if abi not in ABIS or (diagnostic and abi != DIAGNOSTIC_ABI):
        raise ValueError('Unsupported bridge ABI')
    library = f'lib/{abi}/libtrollm_uniffi.so'
    artifact = 'diagnostic APK' if diagnostic else 'ordinary APK'
    with TemporaryDirectory(dir=output.parent) as temp_dir:
        temp = Path(temp_dir)
        packaged = temp / 'packaged.so'
        with ZipFile(apk) as archive:
            if (archive.namelist().count(library) != 1 or
                    not 0 < archive.getinfo(library).file_size <= 256 * 1024 * 1024):
                raise ValueError(f'Expected one trollm native library in {artifact}')
            with archive.open(library) as source, packaged.open('wb') as dest:
                shutil.copyfileobj(source, dest)

        readelf = ndk_bin / 'llvm-readelf'
        if diagnostic:
            validate_android_trace_imports(readelf, packaged)
        apk_build_id, apk_sections, apk_load_delta = read_native_elf(readelf, packaged, abi)
        if any(name == '.symtab' or name.startswith(('.debug', '.zdebug', '.gnu_debug'))
               for name in apk_sections):
            raise ValueError(f'{artifact} native library must be stripped')
        source_build_id, source_sections, _ = read_native_elf(readelf, unstripped, abi)
        if source_build_id != apk_build_id:
            raise ValueError(f'Native symbols have a different ELF build ID from the {artifact}')
        executable_sections = {name for name, section in source_sections.items()
                               if 'X' in section[4] and 'A' in section[4]}
        if not diagnostic:
            check_executable_bytes(unstripped, source_sections, packaged, apk_sections)
        extracted = temp / 'extracted.so'
        keep = sorted(executable_sections | {'.note.gnu.build-id'})
        run_tool([ndk_bin / 'llvm-objcopy', '--strip-debug',
                  *(f'--only-section={section}' for section in keep), unstripped, extracted],
                 'Native symbol extraction')
        build_id, sections, load_delta = read_native_elf(readelf, extracted, abi)
        if build_id != apk_build_id or load_delta != apk_load_delta:
            raise ValueError('Native symbol ELF identity or executable load mapping differs from the APK')
        allowed_tables = {'.symtab', '.strtab', '.shstrtab'}
        required = {'.symtab', '.text', '.note.gnu.build-id'}
        if not required <= sections.keys() or sections.keys() - set(keep) - allowed_tables:
            raise ValueError('Native symbol ELF has unexpected or missing sections')

        for name in executable_sections:
            kind, address, _, size, _ = sections[name]
            packaged_section = apk_sections.get(name)
            if (kind != 'PROGBITS' or packaged_section is None
                    or (address, size) != (packaged_section[1], packaged_section[3])):
                raise ValueError('Native symbol ELF executable section differs from the APK')

        companion = temp / 'libtrollm_uniffi.so'
        metadata = (allowed_tables | {'.note.gnu.build-id'}) & sections.keys()
        write_symbol_image(extracted, companion, (sections[name] for name in metadata))
        sanitized_id, _, sanitized_load_delta = read_native_elf(readelf, companion, abi)
        if (sanitized_id, sanitized_load_delta) != (apk_build_id, apk_load_delta):
            raise ValueError('Sanitized native symbol ELF no longer matches the APK')
        symbol_output = run_tool([readelf, '-W', '-s', companion], 'Native function symbol inspection')
        functions = re.findall(
            r'^\s*\d+:\s+[0-9a-f]+\s+\d+\s+FUNC\s+(\S+)\s+\S+\s+\d+\s+\S+\s*$',
            symbol_output, re.MULTILINE)
        if 'LOCAL' not in functions or re.search(r'^\s*\d+:.*\sFILE\s', symbol_output, re.MULTILINE):
            raise ValueError('Expected local function symbols without source-file symbols')
        with companion.open('rb') as stream:
            for name in (allowed_tables - {'.symtab'}) & sections.keys():
                _, _, offset, size, _ = sections[name]
                stream.seek(offset)
                names = stream.read(size)
                if b'/' in names or b'\\' in names:
                    raise ValueError('Native symbol ELF has path-like names')

        info = {'schemaVersion': 1, 'apkSha256': apk_digest, 'abi': abi,
                'apkLibrary': library, 'elfBuildId': build_id,
                'functionSymbols': len(functions), 'contents': 'function symbol table and ELF layout'}
        staged = temp / 'native-symbols.zip'
        with ZipFile(staged, 'w', compression=ZIP_DEFLATED) as archive:
            archive.write(companion, library)
            archive.writestr('symbols-info.json', json.dumps(info, indent=2) + '\n')
        staged.chmod(0o600)
        staged.replace(output)
    return {'archive': output.name, 'archiveSha256': sha256_file(output), **info}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('apk', type=Path)
    parser.add_argument('--build-info', type=Path)
    parser.add_argument('--abi', action='append', choices=ABIS,
                        help='Expected APK ABI; repeat for a subset (default: the backend ABI set)')
    parser.add_argument('--backend', choices=('stub', 'llama', 'bitnet'), default='stub')
    parser.add_argument('--build-type', choices=('debug', 'release'), default='debug')
    parser.add_argument('--aapt', type=Path)
    parser.add_argument('--expected-target-sdk', type=int)
    parser.add_argument('--expected-source-revision')
    parser.add_argument('--apksigner', type=Path)
    parser.add_argument('--expected-signer-sha256')
    parser.add_argument('--diagnostic-signing', choices=('test', 'dedicated', 'unsigned'))
    parser.add_argument('--ordinary-unsigned', action='store_true')
    parser.add_argument('--test-fixture-signed', action='store_true',
                        help='Verify the independently pinned non-production x86_64 debug fixture signer')
    parser.add_argument('--project-ordinary-signed', action='store_true',
                        help='Require the maintained ordinary production signer and approved history')
    parser.add_argument('--rotation-policy', type=Path,
                        help='Verify a signed ordinary rehearsal APK against an explicit expected rotation policy')
    parser.add_argument('--handset-preview-iteration', type=int,
                        help='Verify a signed, non-debuggable native design preview for direct installation')
    parser.add_argument('--native-symbols-from', type=Path, help='Unstripped diagnostic JNI library')
    parser.add_argument('--native-symbols-output', type=Path, help='Private diagnostic symbol ZIP')
    parser.add_argument('--ndk-bin', type=Path, help='NDK LLVM tools for diagnostic symbol packaging')
    parser.add_argument('--notices', type=Path)
    parser.add_argument('--check-embedded', action='store_true',
                        help='Require the reviewed browser inventory and exact assets')
    args = parser.parse_args()
    # Never leave a stale provenance artifact if packaging validation fails.
    if args.build_info:
        args.build_info.unlink(missing_ok=True)
    checksum = args.apk.with_name(args.apk.name + '.sha256')
    checksum.unlink(missing_ok=True)
    if args.diagnostic_signing:
        if (args.build_type, args.backend, args.abi) != ('release', 'bitnet', ['arm64-v8a']):
            raise ValueError('Diagnostic APK requires a release-optimized arm64-v8a BitNet build')
        if not all((args.native_symbols_from, args.native_symbols_output, args.ndk_bin, args.build_info)):
            raise ValueError('Diagnostic APK requires the private native symbols companion')
        args.native_symbols_output.unlink(missing_ok=True)
    elif any((args.native_symbols_from, args.native_symbols_output, args.ndk_bin)):
        raise ValueError('Native symbols are only packaged for the diagnostic APK')
    elif args.build_type == 'release' and args.backend != 'llama':
        raise ValueError('Ordinary release APK must use the llama backend')
    if args.ordinary_unsigned and (args.diagnostic_signing or args.build_type != 'release'
                                   or args.backend != 'llama' or args.abi):
        raise ValueError('Unsigned ordinary release requires the full ordinary llama ABI set')
    if (args.project_ordinary_signed or args.rotation_policy) and (args.build_type != 'release'
            or args.backend != 'llama' or args.diagnostic_signing or args.ordinary_unsigned or args.abi):
        raise ValueError('Project-signed and rotation rehearsal validation require a signed full ordinary release APK')
    if args.project_ordinary_signed and args.rotation_policy:
        raise ValueError('A rehearsal policy cannot override the maintained project signing identity')
    if args.test_fixture_signed and (args.build_type != 'debug' or args.backend != 'llama'
            or args.abi != ['x86_64'] or args.diagnostic_signing or args.ordinary_unsigned
            or args.handset_preview_iteration is not None or args.project_ordinary_signed or args.rotation_policy
            or not _sha256(args.expected_signer_sha256)
            or args.expected_signer_sha256 in ordinary_certificates() | {HANDSET_PREVIEW_CERTIFICATE_SHA256}):
        raise ValueError('Test fixture APK requires its distinct pinned x86_64 debug signing identity')
    if args.build_type == 'release' and not args.notices:
        raise ValueError('Release APK requires packaged third-party notices')
    if args.handset_preview_iteration is not None and (
            args.build_type != 'debug' or args.backend != 'llama' or args.abi or args.diagnostic_signing
            or args.ordinary_unsigned or not args.notices or not args.expected_target_sdk
            or not args.expected_source_revision):
        raise ValueError('Handset preview requires the ordinary native ABI set, source pin, target SDK and notices')
    if args.check_embedded:
        from android.embedded_web import WEB, verify_package
        verify_package(args.apk, WEB / "dist")
    validated_abis = validate(args.apk, args.backend, args.abi)
    notices_sha256 = validate_notices(args.apk, args.notices) if args.notices else None
    release = (validate_release(args.apk, args.aapt, args.apksigner, args.expected_signer_sha256,
                                args.diagnostic_signing, ordinary_unsigned=args.ordinary_unsigned,
                                expected_target_sdk=args.expected_target_sdk,
                                project_ordinary_signed=args.project_ordinary_signed,
                                rotation_policy=load_rotation_policy(args.rotation_policy, args.expected_signer_sha256)
                                if args.rotation_policy else None)
               if args.build_type == 'release' else {})
    if args.handset_preview_iteration is not None:
        release = validate_handset_preview(args.apk, args.aapt, args.apksigner, args.expected_signer_sha256,
                                          args.handset_preview_iteration, args.expected_target_sdk)
    if args.test_fixture_signed:
        release = {'certificateSha256': validate_release_signature(args.apk, args.apksigner,
                                                                  args.expected_signer_sha256),
                   'applicationVariant': 'ordinary', 'signingIdentity': 'test-fixture'}
    if args.ordinary_unsigned or args.project_ordinary_signed or args.rotation_policy:
        from android.check_apk_locales import verify_packaged_locales
        locales = verify_packaged_locales(args.apk, args.aapt)
        if locales:
            release['verifiedNativeLocales'] = locales
    if args.expected_source_revision is not None:
        release['embeddedSourceRevision'] = verify_source_revision(args.apk, args.expected_source_revision)
    if args.build_info:
        commit = os.environ['CI_COMMIT_SHA']
        if (args.diagnostic_signing or args.ordinary_unsigned) and not re.fullmatch('[0-9a-f]{40}', commit):
            raise ValueError('Private Android handoff requires an exact source SHA-1 commit')
        digest = sha256_file(args.apk)
        if args.diagnostic_signing:
            release['nativeSymbols'] = make_native_symbols(args.apk, digest, args.native_symbols_from,
                                                           args.native_symbols_output, args.ndk_bin)
        info = {'schemaVersion': 1, 'sourceCommit': commit, 'backend': args.backend,
                'buildType': args.build_type,
                'apkSha256': digest, 'minSdk': 33,
                'supportedAbis': list(validated_abis),
                'modelEnginesByAbi': {abi: model_engines(args.backend, abi) for abi in validated_abis},
                'noticesSha256': notices_sha256,
                'pipelineId': os.environ.get('CI_PIPELINE_ID'),
                'jobId': os.environ.get('CI_JOB_ID'), **release}
        args.build_info.write_text(json.dumps(info, indent=2) + '\n')
        checksum.write_text(f'{digest}  {args.apk.name}\n')
    print(f'APK ELF packaging valid for {args.backend} on {", ".join(validated_abis)}')
