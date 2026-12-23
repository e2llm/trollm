"""Verify the native locale resource entries in an ordinary APK or base split."""
import os
from pathlib import Path
import re
import subprocess

from android.check_native_locales import load, read_resources, resource_directory
from release_version import read_version


ROOT = Path(__file__).resolve().parents[2]


def resource_values(directory):
    strings, plurals, _ = read_resources(directory)
    return {**{f'string/{key}': value for key, value in strings.items()},
            **{f'plurals/{key}': value for key, value in plurals.items()}}


def locale_contract(root=ROOT):
    android = root / 'apps/android'
    manifest = android / 'locales/manifest.json'
    version = read_version(root)['versionName']
    if not manifest.is_file():
        if tuple(map(int, version.split('.')[:2])) < (2, 5):
            return {}
        raise ValueError('Ordinary Android locale manifest is missing')
    tags = [entry['code'] for entry in load(manifest)['locales']]
    if len(tags) != len(set(tags)) or 'en' not in tags:
        raise ValueError('Ordinary Android locale manifest is invalid')
    resources = android / 'app/src/main/res'
    values = {'en': resource_values(resources / 'values')}
    for tag in tags:
        if tag != 'en':
            values[tag] = resource_values(resources / resource_directory(tag))
    expected = {}
    for tag, messages in values.items():
        if not messages or set(messages) != set(values['en']):
            raise ValueError(f'Native locale resource coverage differs for {tag}')
        # AAPT may remove a redundant value that is identical to its fallback.
        # Require every value that needs its own configuration to be installed.
        parent = tag.rpartition('-')[0]
        fallback = values.get(parent, values['en']) if tag != 'en' else {}
        expected[tag] = {key for key, value in messages.items() if fallback.get(key) != value}
        if not expected[tag]:
            raise ValueError(f'Native locale has no distinct resource values for {tag}')
    return expected


def config_locale(config):
    if config == '(default)':
        return 'en'
    # Legacy aapt labels resource configs with Android qualifiers, including
    # the pre-BCP47 locale aliases. SDK-qualified values must reach API 33.
    config, _, sdk = config.partition('-v')
    if sdk and (not sdk.isdigit() or int(sdk) > 33):
        return None
    if config.startswith('b+'):
        tag = config[2:].replace('+', '-')
    else:
        match = re.fullmatch(r'([a-z]{2,3})(?:-r([A-Z]{2}|[0-9]{3}))?', config)
        if not match:
            return None
        tag = '-'.join(part for part in match.groups() if part)
    language, suffix, remainder = tag.partition('-')
    # AAPT accepts both spellings. Android lookup falls back to the
    # default resources for he/id qualifiers, even on API 36. Only the
    # legacy iw/in storage names resolve the modern app-locale tags.
    if language in ('he', 'id'):
        return None
    language = {'iw': 'he', 'in': 'id', 'tl': 'fil'}.get(language, language)
    tag = language + suffix + remainder
    return tag if tag != 'en' else None


def validate_locale_resources(report, expected):
    found = {tag: set() for tag in expected}
    locale = None
    for line in report.splitlines():
        config = re.fullmatch(r'      config (.*):', line)
        if config:
            locale = config_locale(config[1])
        elif locale in found:
            resource = re.match(r'        resource 0x[0-9a-f]+ com\.trollm\.app:((?:string|plurals)/[^:]+):', line)
            if resource:
                found[locale].add(resource[1])
    for tag, required in expected.items():
        missing = required - found[tag]
        if missing:
            raise ValueError(f'APK lacks {len(missing)} native locale resources for {tag}: ' + ', '.join(sorted(missing)[:4]))
    return sorted(found)


def verify_packaged_locales(apk, aapt, expected=None):
    if expected is None:
        expected = locale_contract()
    if not expected:
        return []
    if not aapt:
        raise ValueError('Native locale resource validation requires aapt')
    try:
        result = subprocess.run([str(aapt), 'dump', 'resources', str(apk)],
                                capture_output=True, text=True, timeout=60,
                                env=dict(os.environ, LC_ALL='C'), check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError('APK locale resource inspection failed') from error
    return validate_locale_resources(result.stdout, expected)
