#!/usr/bin/env bash
set -euo pipefail
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
output_dir=${1:?usage: build.sh OUTPUT_DIRECTORY}
sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-/opt/android-sdk}}
sdk_jar="$sdk/platforms/android-36/android.jar"
build_tools="$sdk/build-tools/36.0.0"
umask 077
mkdir -p -- "$output_dir"
output_dir=$(cd -- "$output_dir" && pwd)
temporary=$(mktemp -d "$output_dir/share-fixture.XXXXXX")
trap 'rm -r -- "$temporary"' EXIT
mkdir -p "$temporary/classes" "$temporary/dex"
javac --release 8 -Xlint:-options -classpath "$sdk_jar" -d "$temporary/classes" "$source_dir/ShareProbe.java"
jar --create --file "$temporary/classes.jar" -C "$temporary/classes" .
"$build_tools/d8" --min-api 33 --lib "$sdk_jar" --output "$temporary/dex" "$temporary/classes.jar"
"$build_tools/aapt2" link --manifest "$source_dir/AndroidManifest.xml" -I "$sdk_jar" \
    --min-sdk-version 33 --target-sdk-version 36 -o "$temporary/unsigned.apk"
zip -j -q "$temporary/unsigned.apk" "$temporary/dex/classes.dex"
"$build_tools/zipalign" -f 4 "$temporary/unsigned.apk" "$temporary/aligned.apk"
if [[ ! -e "$output_dir/fixture.p12" ]]; then
    keytool -genkeypair -keystore "$output_dir/fixture.p12" -storetype PKCS12 \
        -alias share-acceptance -storepass fixture-only -keyalg RSA -keysize 2048 \
        -dname "CN=Trollm share acceptance fixture" -validity 3650 >/dev/null
fi
"$build_tools/apksigner" sign --ks "$output_dir/fixture.p12" --ks-key-alias share-acceptance \
    --ks-pass pass:fixture-only --out "$output_dir/share-fixture.apk" "$temporary/aligned.apk"
"$build_tools/apksigner" verify --print-certs "$output_dir/share-fixture.apk"
