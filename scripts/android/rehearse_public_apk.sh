#!/usr/bin/env bash
# Build the ordinary unsigned release from the checked-out public source.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"
optimization=()
if [[ "$#" == 1 && "$1" == --optimization ]]; then
    optimization=(-Ptrollm.ordinaryOptimization=true)
elif [[ "$#" != 0 ]]; then
    echo 'Usage: rehearse_public_apk.sh [--optimization]' >&2
    exit 2
fi

: "${ANDROID_HOME:?Set ANDROID_HOME to the pinned Android SDK}"
: "${TROLLM_SOURCE_REVISION:?Set TROLLM_SOURCE_REVISION to the upstream release build-info sourceCommit}"
export ANDROID_NDK_HOME="${ANDROID_NDK_HOME:-$ANDROID_HOME/ndk/28.2.13676358}"
export CMAKE_BUILD_PARALLEL_LEVEL=${CMAKE_BUILD_PARALLEL_LEVEL:-2}
export CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-2}
build_tools="$ANDROID_HOME/build-tools/36.0.0"
test -f "$ANDROID_HOME/platforms/android-36/android.jar"
test -x "$build_tools/aapt" && test -x "$build_tools/zipalign"
if ! grep -Eq '^Pkg\.Revision[[:space:]]*=[[:space:]]*28\.2\.13676358[[:space:]]*$' \
    "$ANDROID_NDK_HOME/source.properties"; then
    echo 'Public rebuild requires Android NDK 28.2.13676358.' >&2
    exit 1
fi
if [[ $(cargo ndk --version) != 'cargo-ndk 3.5.4' ]]; then
    echo 'Public rebuild requires cargo-ndk 3.5.4.' >&2
    exit 1
fi
if [[ $(node --version) != 'v22.22.2' ]] || ! command -v npm >/dev/null; then
    echo 'Public rebuild requires Node.js 22.22.2 and npm, matching the web build.' >&2
    exit 1
fi

# The wrapper and wrapperless recipes must choose the same profile from
# the checked source. Older public releases keep their historical default.
version_code=$(python3 scripts/release_version.py --check | python3 -Ic 'import json,sys; print(json.load(sys.stdin)["versionCode"])')
[[ "$version_code" =~ ^[1-9][0-9]{0,9}$ ]]
if (( version_code >= 95 )); then
    optimization=(-Ptrollm.ordinaryOptimization=true)
fi
python3 scripts/android/make_starter_bundles.py --check

cd apps/android
# F-Droid's source scanner removes Gradle wrapper executables and JARs. A
# packager can explicitly select its verified Gradle installation. The
# ordinary source recipe continues to use the pinned upstream wrapper.
gradle_executable=${TROLLM_GRADLE_EXECUTABLE:-./gradlew}
if [[ -n ${TROLLM_GRADLE_EXECUTABLE:-} ]]; then
    gradle_version=$("$gradle_executable" --version)
    if ! grep -Fxq 'Gradle 8.11.1' <<< "$gradle_version"; then
        echo 'Public rebuild requires Gradle 8.11.1.' >&2
        exit 1
    fi
fi
flags=(--no-daemon --console=plain --max-workers=2 --no-configuration-cache
    '-Dorg.gradle.jvmargs=-Xmx2g -XX:MaxMetaspaceSize=512m -Dfile.encoding=UTF-8'
    -Pkotlin.compiler.execution.strategy=in-process -Ptrollm.rustFeatures=llama
    -Ptrollm.androidBuildType=release -Ptrollm.unsignedOrdinary=true "${optimization[@]}")
"$gradle_executable" "${flags[@]}" --init-script ../../scripts/android-sbom.gradle :app:exportAndroidNotices
notices=app/build/generated/third-party-notices/assets
python3 ../../scripts/android/make_apk_notices.py --backend llama \
    --android-inventory app/build/reports/android-notices.json --ndk "$ANDROID_NDK_HOME" --output "$notices"
# The ordinary APK includes the editor and pinned Perfetto viewer. Build and
# audit them in this checkout before Gradle stages the reviewed inventory.
(
    cd ../flow-review/web
    npm ci --no-audit --no-fund --fetch-retries=2 --fetch-timeout=60000
    npm run prepare:editor
    npm run audit:prebuild
    npm run build
    npm run audit:final
)
"$gradle_executable" "${flags[@]}" :app:assembleRelease
apk=app/build/outputs/apk/release/app-release-unsigned.apk
python3 ../../scripts/check-android-apk.py "$apk" --check-embedded --backend llama --build-type release --ordinary-unsigned \
    --expected-target-sdk 36 --expected-source-revision "$TROLLM_SOURCE_REVISION" \
    --aapt "$build_tools/aapt" --notices "$notices/THIRD_PARTY_NOTICES.txt"
python3 ../../scripts/android/check_store_native.py --zipalign "$build_tools/zipalign" "$apk"
sha256sum "$apk"
