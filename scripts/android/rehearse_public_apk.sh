#!/usr/bin/env bash
# Build the ordinary unsigned release from the checked-out public source.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$root"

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

python3 scripts/release_version.py --check
python3 scripts/android/make_starter_bundles.py --check

cd apps/android
flags=(--no-daemon --console=plain --max-workers=2 --no-configuration-cache
    '-Dorg.gradle.jvmargs=-Xmx2g -XX:MaxMetaspaceSize=512m -Dfile.encoding=UTF-8'
    -Pkotlin.compiler.execution.strategy=in-process -Ptrollm.rustFeatures=llama
    -Ptrollm.androidBuildType=release -Ptrollm.unsignedOrdinary=true)
./gradlew "${flags[@]}" --init-script ../../scripts/android-sbom.gradle :app:exportAndroidNotices
notices=app/build/generated/third-party-notices/assets
python3 ../../scripts/android/make_apk_notices.py --backend llama \
    --android-inventory app/build/reports/android-notices.json --ndk "$ANDROID_NDK_HOME" --output "$notices"
./gradlew "${flags[@]}" :app:assembleRelease
apk=app/build/outputs/apk/release/app-release-unsigned.apk
python3 ../../scripts/check-android-apk.py "$apk" --backend llama --build-type release --ordinary-unsigned \
    --expected-target-sdk 36 --expected-source-revision "$TROLLM_SOURCE_REVISION" \
    --aapt "$build_tools/aapt" --notices "$notices/THIRD_PARTY_NOTICES.txt"
python3 ../../scripts/android/check_store_native.py --zipalign "$build_tools/zipalign" "$apk"
sha256sum "$apk"
