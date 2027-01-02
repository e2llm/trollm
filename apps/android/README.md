# Use and build trollm on Android

Choose **Manage flows → Create from example** to open the local
flow editor. Choose **Try on this phone**, review and install the revision,
and use the normal native setup before Start. **Revisions** reopens an older
copy or changes the active default. **View timeline** and **View in Perfetto**
work for stopped recorded runs and prompt reruns. The editor and viewer come
with the APK and initialize only when selected. In 2.4.1 the run, workers
and System tracks start expanded. Turning the phone keeps your selection,
zoom and any groups you folded.
[Customize a flow](../../docs/FLOW-EDITOR.md) · [Explore recorded time](../../docs/PERFETTO.md)

In 2.5.2, **Settings → About trollm** displays the version, Android update
code, build type and source revision. **Settings → Your data** explains what
the app saves and sends. In 2.5.0 both entries are under **Manage flows**.
**Send to phone** supports scoped pairing and
published revisions from a personal HTTPS installation. An installed revision
works locally even after the workspace disconnects.
[Pair a personal workspace](../../docs/PERSONAL-PAIRING.md)

The ordinary trollm app uses package ID `com.trollm.app` and runs on
Android 13 or newer. For a first run, open **Summarize text** in the
**Flow library**, enter a short passage and let the app download and verify
its model. After that download, the starter works offline. The walkthrough
covers setup, model preparation and your first local answer.

Open **Settings → Language** in the library for all 29 language options.
Use [Summary-30](../../docs/SUMMARY-BENCHMARK-ANDROID.md) on a 64-bit phone
and [compare measurements locally](https://camp.trollm.im/measurements/).
Upgrading from 2.4.1 or earlier requires the project APK first. Follow
the [update instructions](../../docs/INSTALL-ANDROID.md#choose-your-apk)
to preserve installed work.

[Install and verify the signed APK](../../docs/INSTALL-ANDROID.md) ·
[Choose a model](../../docs/SUPPORTED-MODELS.md) ·
[Share input or prepare one flow for someone else](../../docs/ANDROID-FLOW-SHARING.md)

On a 64-bit device the ordinary APK includes the BitNet CPU engine alongside
llama.cpp. The example and verified model download work through the regular
flow library. [Run BitNet on Android](../../docs/BITNET.md#try-it-on-android)

Choose **Benchmark this phone** in the library to prepare six pinned model
configurations, run Summary-30 and save private measurements. In 2.5.2,
**Compare or contribute** compares saved campaigns on this phone without an
account. **Check contribution access** lets you check eligibility before
downloading models. Direct sending requires Camp support and a verified
return link. You can always save a file and open it in Camp yourself.
[Run Summary-30](../../docs/SUMMARY-BENCHMARK-ANDROID.md)

## Work on the app

Kotlin and Compose own the screens, Android downloads, encrypted credentials
and the foreground worker. The Rust executor runs the flow through UniFFI.
Start with the [architecture](../../docs/ARCHITECTURE-ANDROID.md) and
[contributor checks](../../CONTRIBUTING.md).

Edit a bundled starter in [flows/starters](../../flows/starters/). Update any
affected setup checksum and run these commands from the repository root.

```sh
python3 scripts/android/make_starter_bundles.py
python3 scripts/android/make_starter_bundles.py --check
```

The Android installer checks the bundle's file hashes. Those hashes protect
integrity relative to the manifest. Review the author, the requested
connections and the tool grants before importing a flow. A tool can read or
change data using the access you grant. Keep credentials in the Android
connection settings and out of bundles and logs.
[Flow security](../../SECURITY.md) ·
[Try Android file sharing with synthetic data](../../scripts/android/share_acceptance/README.md)

Under **Before you run**, choose
[**Check connected tools**](../../integrations/mcp/README.md#check-connected-tools)
to see which required tools the selected service exposes to your connection.
The action requests the tool list without running a tool or model.

## Local prerequisites

Use JDK 17, Rust 1.90.0, Android SDK Platform 36, Build Tools 36.0.0,
NDK 28.2.13676358 and Python 3.11 or later. The Gradle wrapper pins Gradle
8.11.1. The project pins Android Gradle Plugin 8.10.1 and Kotlin 2.1.20.
Native builds also need CMake, a C++ toolchain and libclang. Check available
RAM and disk before a native build or model download.

Set `ANDROID_HOME` to your SDK and accept the SDK licenses. Install
`platforms;android-36`, `build-tools;36.0.0` and `ndk;28.2.13676358`
through the SDK manager. From the repository root, install the Rust targets
and the pinned cargo-ndk.

```sh
export ANDROID_NDK_HOME="$ANDROID_HOME/ndk/28.2.13676358"
rustup target add aarch64-linux-android armv7-linux-androideabi x86_64-linux-android wasm32-unknown-unknown
cargo install --locked cargo-ndk --version 3.5.4
```

<a id="building"></a>

## Prepare the embedded web assets

An Android build also needs the portable editor and pinned Perfetto assets
from the same source checkout. Install Node.js 22.12 or newer and Python 3.11
or newer, and use the workspace's pinned Rust toolchain with the Wasm target
installed above. From the repository root, prepare, audit and build the web
distribution before running Gradle.

```sh
(
  cd apps/flow-review/web
  npm ci
  npm run prepare:editor
  npm run audit:prebuild
  npm run build
  npm run audit:final
)
```

The web build produces the asset inventory and notices. The Android build
verifies the inventory and packages the editor and Perfetto in distinct
app-private resource paths. Keep these generated outputs and dependencies
out of Git. Use [the web build guide](../flow-review/README.md) for the
portable reviewer and its own checks.

After building the APK, verify the embedded files from the repository root
while the matching web distribution is still available. Substitute the path
to the APK you built.

```sh
python3 scripts/android/embedded_web.py --apk apps/android/app/build/outputs/apk/debug/app-debug.apk
```

The asset check verifies the packaged inventory. A real WebView and model
run on the intended device establish offline launch, rendering, memory
behavior and flow quality separately.

## Local builds

From `apps/android/`, start with the deterministic stub.

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=stub \
  :app:testDebugUnitTest :app:assembleDebug :app:lintDebug
```

The native backend defaults to llama.cpp. For a smaller local build on an
arm64 phone, request one ABI and check the output.

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=llama \
  -Ptrollm.androidAbis=arm64-v8a :app:assembleDebug
python3 ../../scripts/check-android-apk.py app/build/outputs/apk/debug/app-debug.apk \
  --backend llama --abi arm64-v8a
```

Omit `trollm.androidAbis` and the checker's `--abi` for the ordinary
three-ABI build, which packages arm64-v8a, armeabi-v7a and x86_64. Gradle
generates Kotlin bindings and JNI libraries under `app/build/generated/`.
Use `-Ptrollm.buildRoot=/path/to/builds` to move Gradle outputs and update
the paths in the commands accordingly. The native build defaults to two
parallel CMake jobs and respects `CMAKE_BUILD_PARALLEL_LEVEL`.

For device checks, select one authorized device with `adb -s SERIAL` and
install the APK that matches its ABI. Exercise a bundled starter and
interruption and recovery on the intended Android build. Stub checks cover
scripted execution and Android wiring. Native model loading and inference
require the native APK and the intended model on the target device.

Local debug builds sign with the developer's Android debug key. An in-place
update requires the same package ID and signer as the installed APK. Keep
any installation with runs or models you still need while testing a
different signer.

### Sign your own release build

Create a private signing key outside the checkout. Gradle uses the same
four inputs for an ordinary release and a locally signed diagnostic release.

```bash
keytool -genkeypair -keystore /secure/path/trollm-release.jks \
  -alias trollm-release -storetype JKS -keyalg RSA -keysize 3072 -validity 10000
export TROLLM_RELEASE_KEYSTORE_PATH=/secure/path/trollm-release.jks
export TROLLM_RELEASE_KEY_ALIAS=trollm-release
read -r -s -p 'Keystore password: ' TROLLM_RELEASE_STORE_PASSWORD
printf '\n'
export TROLLM_RELEASE_STORE_PASSWORD
export TROLLM_RELEASE_KEY_PASSWORD="$TROLLM_RELEASE_STORE_PASSWORD"
```

Set `TROLLM_RELEASE_KEY_PASSWORD` separately if the key uses a different
password. Keep the keystore and passwords out of source control and logs.
From `apps/android/`, generate third-party notices before assembling.

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=llama \
  -Ptrollm.androidBuildType=release --init-script ../../scripts/android-sbom.gradle \
  :app:exportAndroidNotices
python3 ../../scripts/android/make_apk_notices.py \
  --android-inventory app/build/reports/android-notices.json \
  --ndk "$ANDROID_NDK_HOME" --backend llama \
  --output app/build/generated/third-party-notices/assets
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=llama \
  -Ptrollm.androidBuildType=release \
  :app:testReleaseUnitTest :app:assembleRelease :app:lintRelease
unset TROLLM_RELEASE_STORE_PASSWORD TROLLM_RELEASE_KEY_PASSWORD
```

Check the package, signer and digest before installing or distributing the
APK. Gradle takes the product version and Android update code from the root
workspace manifest. Keep the signing key and use its certificate for future
updates to this installation. [Versioning](../../docs/VERSIONING.md)

```sh
apk=app/build/outputs/apk/release/app-release.apk
tools="$ANDROID_HOME/build-tools/36.0.0"
"$tools/aapt" dump badging "$apk"
"$tools/apksigner" verify --verbose --print-certs "$apk"
sha256sum "$apk"
```

### Rebuild the unsigned ordinary APK from a public tag

For an F-Droid-style reproducibility check, use the exact public tag and
the pinned tools above in a clean Linux environment without Android signing
inputs. The rehearsal uses Node.js 22.22.2 and npm, plus the
`wasm32-unknown-unknown` target for the browser editor. Save `app-release.apk`, `build-info.json` and `SHA256SUMS`
from that same release in a directory outside the checkout.
[Verify those downloads and the upstream signing certificate](../../docs/INSTALL-ANDROID.md#verify-the-download).

From the repository root, set `RELEASE_ASSETS` to the absolute path to
that directory and use `sourceCommit` from its verified build metadata.
That value is embedded in the APK. The curated public checkout has its own
Git hash.

```sh
export TROLLM_SOURCE_REVISION=$(python3 -c \
  'import json, sys; print(json.load(open(sys.argv[1]))["sourceCommit"])' \
  "$RELEASE_ASSETS/build-info.json")
scripts/android/rehearse_public_apk.sh
PATH="$ANDROID_HOME/build-tools/36.0.0:$PATH" apksigcopier compare --unsigned \
  "$RELEASE_ASSETS/app-release.apk" \
  apps/android/app/build/outputs/apk/release/app-release-unsigned.apk
```

The recipe defaults to the pinned Gradle wrapper. When a source scanner
removes the wrapper files, set `TROLLM_GRADLE_EXECUTABLE=gradle` to use the
builder's Gradle installation. The script verifies that it reports exactly
Gradle 8.11.1 before starting the ordinary unsigned release commands.

Release builds use the supplied source revision for native build metadata.
Rust and CMake map local source and cache paths to stable labels so that
the checkout location can change between builds. Use the pinned toolchain
and a clean Cargo configuration. The release tasks set explicit compiler
flags, preserving `CARGO_ENCODED_RUSTFLAGS` or, if absent, `RUSTFLAGS`.
These take precedence over custom target and build flags in Cargo
configuration files. Local overrides can change the APK.

The [build script](../../scripts/android/rehearse_public_apk.sh) checks the
starter archives, builds and audits the browser assets and produces an
unsigned APK with notices. It verifies the embedded revision, editor,
Perfetto assets, native libraries and APK alignment. The signature
comparison checks whether the rebuilt APK matches the signed upstream APK
after copying its signature. Record the tag, builder tools and result for
the specific release you checked.
[F-Droid reproducible builds](https://f-droid.org/en/docs/Reproducible_Builds/) ·
[apksigcopier comparison](https://github.com/obfusk/apksigcopier#compare-copy--verify)

## Run history and recovery

**Run history** reopens saved runs and reports. Tap **Resume saved run**
after an interruption to start a recovery worker from the saved state. If a
remote write may have taken effect, check its destination before trying it
again. Cancel stops the run at a supported boundary. Any remote changes
already made remain in effect.

Android keeps runs and bundles in app-private storage. Model downloads must
match the expected size and SHA-256 before the app uses them. The Rust loader
verifies the model again. Separate app installations have separate stores.
[Model preparation](../../docs/MODEL-PREPARATION.md) ·
[Your data on Android](../../docs/ANDROID-DATA.md)

## Run evidence on Android

Select **Save extra run details → Measurements only** before starting a
flow. After the worker stops, open it from **Run history**. **View timeline**
opens the compact summary, **View in Perfetto** loads the packaged viewer
and **Save Perfetto trace…** preserves the recording for another machine.
Each **Prompt reruns** session has its own trace. For CSV analysis, choose
**Raw timelines** and save the worker JSONL. Coverage warnings stay visible.
If a WebView or device cannot open a recording, the native summary and
export remain useful. **Saved run data → Reproduction details** shows the
captured APK, model and installation identities when available.
[Trace controls, coverage and storage limits](../../docs/PERFETTO.md)

Ordinary trollm supports local run capture, device measurements, saved-prompt
replay and reviewed export. Before Start or cold Resume, open **Save extra
run details**. It defaults to **Off**. **Measurements only** keeps timings,
device readings and identifiers. **Measurements and text** can also retain
prompts, replies and tool results. A flow can limit the available capture
levels through its setup. The person starting the run chooses what to
capture and where to export it.

After a run, open **Saved run data → View prompts and replies**. Select a
prompt and choose **Run this prompt again…** to generate another reply
with the saved settings and tools disabled. For reviewed input from a
workstation, open the verified model's **Setup details** and choose **Run
prompts from a file…**. Find completed sessions under **Manage flows →
Prompt reruns**. [Prepare and replay reviewed model calls](../../integrations/evidence/replay/README.md#run-saved-calls-on-a-diagnostic-phone)

Use **Export run data… → Preview export** before saving or sharing.
Device identifiers and arbitrary secrets in input or tool data can remain
after automatic filtering.

**Save tool calls and results** separately captures evidence for a replay
of the flow. Enable it before the source run. When the run ends, open
**Review tool recording**, save its ZIP and keep the displayed journal
SHA-256 separately for verification.
[Replay recorded tools](../../docs/RECORDED-TOOL-REPLAY.md#start-from-android) ·
[Review and compare run evidence](../../docs/DIAGNOSTIC-AND-HOSTED.md)

**Device measurements** reports available CPU, memory, thermal and battery
samples. Many readings describe the process or device as a whole. See the
profiling guide for matching readings to a model call and for interpreting
values the device cannot measure.
[Hardware profiling](../../integrations/evidence/ANDROID-HARDWARE-PROFILING.md) ·
[Optional Perfetto lab traces](../../integrations/evidence/ANDROID-PERFETTO.md)

### Save and verify a detailed archive

When a stopped worker has an archive, open **Detailed archive files** in
**Saved run data**. Review its manifest, files and omission counts before
choosing **Save all as ZIP**. To verify the saved archive locally, run
these commands from the repository root.

```sh
python3 scripts/android/unpack_diagnostic_archive.py worker.zip --output private-worker
python3 scripts/android/verify_segment_archive.py private-worker/manifest.json
```

[Replay reviewed Android segments](../../integrations/evidence/replay/README.md#replay-reviewed-android-segments)

## Diagnostic APK

Build the diagnostic variant from source when you need its extra model and
evidence tools, then install it on an arm64 test device. It has a separate
package ID and its own models and run history. Its debug APK uses the
developer debug key.

```sh
# From apps/android/
./gradlew --no-daemon --max-workers=2 -Ptrollm.diagnostic=true \
  -Ptrollm.rustFeatures=bitnet -Ptrollm.androidAbis=arm64-v8a :app:assembleDebug
tools="$ANDROID_HOME/build-tools/36.0.0"
"$tools/aapt" dump badging app/build/outputs/apk/debug/app-debug.apk
"$tools/apksigner" verify --print-certs app/build/outputs/apk/debug/app-debug.apk
```

Check for package `com.trollm.app.diagnostic.rc` and ABI `arm64-v8a`.
For a locally signed diagnostic release, use the release steps above and
pass the same three variant flags to both Gradle invocations. Generate
notices with `--backend bitnet`. The diagnostic variant includes native
phase instrumentation. Its release manifest permits shell profiling.
Use a controlled device for profiling and review any trace before sharing.
[BitNet pilot](../../docs/BITNET-PILOT.md) ·
[Capture native model phases](../../integrations/evidence/ANDROID-PERFETTO.md#capture-native-model-phases)

In the diagnostic app, open **Setup details → Check this model** to run a
bounded, tool-free model check. To provision a missing model from a file,
choose **Use local GGUF**. The app verifies the file size and SHA-256
against the flow's model pin before installing it.
[Compare a tested model on Android](../../integrations/evidence/README.md#send-a-tested-candidate-to-the-diagnostic-phone)

### Import a measured Genie device profile

Use an independently provisioned Qualcomm model and QAIRT runtime to
measure a supported device. In the diagnostic app, open **Manage flows →
Genie device profile** and select the verified envelope and the original
profile. The app checks the original file's SHA-256 and reported device
identity. Review the measurements before saving or sharing them.
[Genie profile preparation and verification](../../integrations/evidence/GENIE-PROFILE.md)

## Android-installed additional CAs

trollm configures platform HTTPS to trust the device's system roots and
CAs installed by its user or administrator. This configuration is supplied
to Android for model downloads through DownloadManager. Certificate-chain
and hostname checks still apply. Restart trollm after changing the Android
trust store. A browser on another device has its own trust settings. Rust
MCP gateways have separate configuration.
[App network security configuration](app/src/main/res/xml/network_security_config.xml)

## Optional additional MCP roots

A developer or operator can supply approved CA certificates in the app's
private `files/trollm/trust/mcp-roots.pem`. When the file is absent, the
gateway uses the default Mozilla roots. A present file must be readable,
nonempty PEM and at most 128 KiB. The additional roots apply to every MCP
endpoint in that app, with normal hostname and signature checks. New
gateways read the file when they start.

For a local debug APK, use its device serial and stage a reviewed PEM in
the same directory before renaming it into place.

```sh
adb -s "$DEVICE_SERIAL" shell run-as com.trollm.app mkdir -p files/trollm/trust
adb -s "$DEVICE_SERIAL" exec-in run-as com.trollm.app tee files/trollm/trust/mcp-roots.pem.tmp \
  < /path/to/approved-ca.pem > /dev/null
adb -s "$DEVICE_SERIAL" shell run-as com.trollm.app chmod 600 files/trollm/trust/mcp-roots.pem.tmp
adb -s "$DEVICE_SERIAL" shell run-as com.trollm.app mv \
  files/trollm/trust/mcp-roots.pem.tmp files/trollm/trust/mcp-roots.pem
```

Use the diagnostic package ID in these commands for a diagnostic debug
build. Removing the PEM restores default roots for new gateways. Check the
expected TLS connection and the intended account from the target device.
[MCP connection review](../../integrations/mcp/README.md) ·
[Deployment trust](../../docs/SECURITY-ENTERPRISE.md)
