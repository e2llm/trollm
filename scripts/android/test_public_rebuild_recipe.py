"""The ordinary public recipe must retain its build and variant after F-Droid scanning."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

RECIPE = Path(__file__).with_name('rehearse_public_apk.sh')


class PublicRebuildRecipe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.recipe = self.root / 'scripts/android/rehearse_public_apk.sh'
        self.recipe.parent.mkdir(parents=True)
        shutil.copyfile(RECIPE, self.recipe)
        self.android = self.root / 'apps/android'
        self.android.mkdir(parents=True)
        (self.root / 'apps/flow-review/web').mkdir(parents=True)
        self.bin = self.root / 'bin'; self.bin.mkdir()
        self.sdk = self.root / 'sdk'; self.sdk.mkdir()
        (self.sdk / 'platforms/android-36').mkdir(parents=True)
        (self.sdk / 'platforms/android-36/android.jar').touch()
        (self.sdk / 'ndk/28.2.13676358').mkdir(parents=True)
        (self.sdk / 'ndk/28.2.13676358/source.properties').write_text('Pkg.Revision = 28.2.13676358\n')
        tools = self.sdk / 'build-tools/36.0.0'; tools.mkdir(parents=True)
        for name in ('aapt', 'zipalign'):
            self.executable(tools / name, 'exit 0')
        self.executable(self.bin / 'cargo', 'echo "cargo-ndk 3.5.4"')
        self.executable(self.bin / 'node', 'echo v22.22.2')
        self.executable(self.bin / 'npm', 'exit 0')
        self.executable(self.bin / 'python3', '''
if [[ "$1" == -Ic ]]; then exec "$RECIPE_TEST_PYTHON" "$@"; fi
if [[ "$1" == scripts/release_version.py && "$2" == --check ]]; then
    printf '{"versionCode":%s}\\n' "${RECIPE_TEST_CODE:-95}"
fi
''')
        self.gradle_driver = '''
if [[ ${1:-} == --version ]]; then
    echo "Gradle ${RECIPE_TEST_GRADLE_VERSION:-8.11.1}"
    printf '%s\\n' "$0 version" >> "$RECIPE_TEST_TRACE"
    exit 0
fi
printf '%s %s\\n' "$0" "$*" >> "$RECIPE_TEST_TRACE"
case "$*" in
    *:app:assembleRelease*)
        mkdir -p app/build/outputs/apk/release
        printf 'synthetic fixture' > app/build/outputs/apk/release/app-release-unsigned.apk
        ;;
esac
'''
        self.executable(self.android / 'gradlew', self.gradle_driver)
        self.executable(self.bin / 'gradle', self.gradle_driver)
        self.env = {'PATH': str(self.bin) + os.pathsep + os.defpath,
                    'ANDROID_HOME': str(self.sdk), 'TROLLM_SOURCE_REVISION': 'a' * 40,
                    'RECIPE_TEST_TRACE': str(self.root / 'trace'), 'RECIPE_TEST_PYTHON': sys.executable}

    @staticmethod
    def executable(path, content):
        path.write_text('#!/bin/bash\nset -euo pipefail\n' + content + '\n')
        path.chmod(0o755)

    def execute(self, **env):
        return subprocess.run(['bash', str(self.recipe)], cwd=self.root,
                              env={**self.env, **env}, capture_output=True, text=True)

    def trace(self):
        path = self.root / 'trace'
        return path.read_text() if path.exists() else ''

    def test_default_wrapper_still_builds_the_ordinary_unsigned_variant(self):
        result = self.execute()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('./gradlew ', self.trace())
        self.assertNotIn('gradle version', self.trace())
        self.assertIn('-Ptrollm.rustFeatures=llama', self.trace())
        self.assertIn('-Ptrollm.unsignedOrdinary=true', self.trace())
        self.assertEqual(self.trace().count('-Ptrollm.ordinaryOptimization=true'), 2)
        self.assertIn(':app:assembleRelease', self.trace())

    def test_explicit_verified_gradle_can_build_after_wrapper_is_removed(self):
        (self.android / 'gradlew').unlink()
        result = self.execute(TROLLM_GRADLE_EXECUTABLE='gradle')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('gradle version', self.trace())
        self.assertNotIn('./gradlew ', self.trace())
        self.assertIn(':app:exportAndroidNotices', self.trace())
        self.assertIn('-Ptrollm.unsignedOrdinary=true', self.trace())
        self.assertEqual(self.trace().count('-Ptrollm.ordinaryOptimization=true'), 2)
        self.assertIn(':app:assembleRelease', self.trace())

    def test_legacy_source_codes_keep_their_earlier_profile(self):
        result = self.execute(RECIPE_TEST_CODE='94')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(':app:assembleRelease', self.trace())
        self.assertNotIn('ordinaryOptimization', self.trace())

    def test_invalid_version_cannot_silently_select_the_legacy_profile(self):
        result = self.execute(RECIPE_TEST_CODE='null')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.trace(), '')

    def test_explicit_wrong_gradle_is_rejected_before_build(self):
        result = self.execute(TROLLM_GRADLE_EXECUTABLE='gradle', RECIPE_TEST_GRADLE_VERSION='8.11')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires Gradle 8.11.1', result.stderr)
        self.assertNotIn(':app:assembleRelease', self.trace())


if __name__ == '__main__':
    unittest.main()
