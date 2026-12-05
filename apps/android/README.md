# trollm Android development

The Kotlin/Compose app uses the Rust runtime through UniFFI. This is an experimental
app targeting Android 13/API 33+, with S21-class hardware or newer as the
phone target. See the [installation guide](../../docs/INSTALL-ANDROID.md) to
download and verify a released APK.

The included app has flow installation, run history, foreground run ownership
and execution controls. Source includes verified model downloads and a browser
OAuth client with grant-bound refresh; manual Bearer setup remains supported.
Tokens and OAuth state use Keystore-backed encrypted storage by MCP server name.
The source includes advanced per-flow overrides and bundled **Summarize text**,
**Browse and summarize** and **Check a total** starters, installed idempotently
before flow listing. The library features a saved active/interrupted run or the
verified bundled Summarize text starter, with other flows and retained history
in rows. Versions and complete identities remain in each item's details.
Ordinary download transfer/recovery and actual OAuth refresh still need device
acceptance; this is not a ready consumer journey.

New and retried model downloads wait for an unmetered network by default;
metered use requires a choice on the preparation screen, and roaming is blocked.
**Download model** selects one model. **Download remaining models** explicitly
queues the remaining distinct assets and shows their combined size. The active
Android transfer survives leaving the screen; admitting the rest of a batch
requires that screen to remain open. Old active transfers retain their original
policy and display Cancel/Retry guidance. Verified models are preserved.
Model cards show readable sizes and transfer percentages using Android's received
bytes and the pinned expected size; unknown totals remain indeterminate. File
verification has its own status and does not imply that a model is loaded.
Cancelling a download asks for
confirmation before discarding that model's partial transfer and stopping the
remaining batch queue. Ready models stay saved.

The app follows the system's light or dark appearance. Filled buttons start the
primary task. Outlined buttons provide secondary actions, and chevrons open
details or choices. **Manage flows** sits beside the library title and groups
import, connection and Moray actions. Input, download
requirements and connection prerequisites share a flow screen; visiting a
connection keeps that flow's draft and exact identity. Explicit Start hands off
through a retained owner, so rotation reattaches to its result. A restored
unconfirmed Start directs the user to run history instead of resubmitting it.
Typed worker activity and the last recorded step have separate labels. Observation
failure clears stale live controls, and pending lifecycle commands await fresh
worker evidence. Final reports and copying precede diagnostics and Moray actions.
Technical events retain the reader's position with **Jump to latest**. Server
setup keeps browser sign-in separate from manual tokens; token text is still
cleared on leave/background. Import keeps its author-verification warning and
offers to open the exact installed revision. Device acceptance remains scoped
to the observations below.

The browser starter asks for a browser name/ID, a page URL and an optional
question. Runtime argument checks keep calls on that browser and bind the open
action to the supplied URL. The runtime supplies the exact newly opened tab ID
to reading; it rejects a conflicting model ID before dispatch and does not list
other tabs. Qwen opens and reads the page; Gemma receives its
exact artifact and has no tools. Empty, truncated or oversized results fail.

The **Check a total** starter asks for text describing exactly two item amounts
and a separate budget, entered as a decimal without currency signs. Qwen selects
the two operands for the built-in calculator; the runtime binds the saved sum
and your budget for a direct comparison, with no model invocation for that step.
Gemma receives the original input and both exact
results, then Qwen produces a final report. It needs no MCP connection or sign-in
and reuses the browser starter's pinned models. It performs no browser or purchase
actions. Arithmetic is exact for the selected operands; selection and advice are
model work. Its scripted tests do not establish native-device acceptance.

Source includes prepared-list tools, explicit child returns, bounded observations
and correlated timing.
Host checks use scripted dependencies. The [recorded v342 runs](../../examples/run-342/README.md)
used an earlier APK and remain separate observations.

Edit starters under `flows/starters/`, update their setup pins if needed, and run
`python3 scripts/android/make_starter_bundles.py` from the repository root. The
Python helper tests verify that all three committed assets match their sources.
Setup pins Hugging Face revision URLs, sizes and SHA-256 hashes for the GGUF
weights; no vision/audio projectors are downloaded.

After explicit Start/Resume, up to two task-referenced native slots prepare in
parallel, with streaming SHA-256 verification before construction and reuse within
the run; plans referencing more than two slots retain lazy loading for all slots. UI/notifications show foreground verification,
loading and generation without background preparations overwriting them. See
[model preparation](../../docs/MODEL-PREPARATION.md). Persistent interrupted progress needs explicit Resume
after worker loss; startup never preloads models or replays a run. Interruptible
retry delays, durable cancellation, readable history and typed bridge errors
are also present.

On 2026-10-19, signed **0.1.0-rc.5 / Android code 6** passed email-OTP OAuth
login/callback and connection persistence after cold reopen on an 8 GiB API 36
x86_64 emulator. Live MCP open/read and a bounded native browser known-answer
check passed with Qwen3.5-0.8B and Gemma 4 E2B, including exact source information
and service/wake-lock cleanup. Earlier scoped checks covered signed updates,
controls, recovery and page guards on their respective builds.

Actual OAuth refresh, ordinary download transfer/recovery, Doze-specific behavior
and physical-phone acceptance remain open. The earlier emulator download attempt
was blocked by Android's validated-network connectivity check; it does not
establish a current outage. Emulator results do not establish phone
performance or arbitrary-page accuracy. See [versioning](../../docs/VERSIONING.md)
for the identity of each release.

## On-device data layout

The app passes `filesDir` to the Rust runtime, which creates
`filesDir/trollm/` per ARCHITECTURE-ANDROID.md §8 (`flows/`, `tasks/`,
`bundles/`, `models/`, `runs/`, `cache/mcp/`). Flow bundles are installed via
the Install screen (uncompressed ustar tar + `manifest.json` with per-file
sha256s; format decision documented in `crates/trollm-uniffi/src/tar.rs`);
flows with setup descriptors use the app's model preparation/download screen.
Downloads are sequential, size/SHA-256 verified and published to immutable
hash-named files in app-specific external storage. Rust rehashes weights before
native loading; effective paths/settings are saved per run for cold resume.
Legacy manually provisioned `models/<slot>.gguf` plus matching
`models/<slot>.gguf.sha256` remain supported. Airgap bundles can still be
installed from the file picker after `adb push`.


## Run history and recovery

The flow list discovers durable run UUIDs from app preferences and the runtime's
`trollm/runs` directories. Rows show the available flow title/id, start time and
outcome, newest first, with the UUID under **Technical details**. Missing or
corrupt metadata keeps the row accessible with unknown fields. Lightweight snapshot summaries
avoid scanning event logs; active rows refresh while the screen is visible.
Back keeps history; selection/input survives
activity recreation, and launching the app restores the last selected run.
Notifications open their run UUID. Existing runs can be viewed even if their
original flow is no longer installed. On process restart, Resume invokes the
runtime's cold-recovery API for that UUID and reattaches foreground ownership;
Pause/Cancel need a live runtime handle and expose FFI errors in the UI.
Cancel asks for confirmation and explains that remote effects are not rolled back.
Run controls wrap at narrow widths; the main status is a polite accessibility
announcement. Flow/history loading and empty states are explicit. The final
report is selectable and can be copied; technical events remain opt-in and can
be copied only by an explicit action. Manual-token removal has its own confirmation
and preserves active OAuth sign-in and other saved connections.

Pause/Cancel also interrupt retry delays. Resume continues the remaining delay;
cancellation skips authored retries and persists a cancelled outcome for cold
history. Native inference and synchronous network calls still observe control
at their next boundary. User pause remains an in-process hold; process loss
requires explicit Resume under the existing recovery safeguards.

The foreground service observes each UUID once and retains shared ownership
until all attached runs finish. A polling error does not remove an owner.
A ten-minute timed wake-lock lease is renewable every five minutes only after a
successful active-worker observation; read errors cannot renew it. Pause/terminal
cleanup and destruction release it, so long bounded runs can exceed one hour.
Pure Kotlin/JUnit tests cover the renewal decision, bounded bundle input, identity and service ownership;
device navigation/restart and real FFI checks provide separate integration validation.

Bindings generation uses `--metadata-no-deps --no-format`: exported bridge
types all belong to the workspace crate, so resolving optional/platform-only
dependencies and invoking an external Kotlin formatter are unnecessary.

## UI presentation

`ui/TrollmTheme.kt` owns colours, typography, shapes and system/keyboard insets.
`ui/UiComponents.kt` provides the shared headers, menus, disclosures and labelled
status surfaces. `AppNavigation.kt` retains the active destination through a
connection visit. `RunStartViewModel.kt` owns the explicit start request and its
genuine UUID until navigation acknowledges it; saved state contains only its key
and a returned ID, never credentials or a fabricated run. It creates no request
when a screen opens. Run colours come from typed phase/worker state in
`RunPresentation.kt` and `RunHistoryEntries.kt`, never from model prose.
`ModelDownloadPresentation.kt` formats byte counts and progress without changing
download or readiness decisions. Android's queued and network-waiting states are
distinct, and unreadable credential storage does not become a missing sign-in.
The read-only bridge verifies the installed root and referenced children before
showing **No model files required** for a setup-free flow. JVM tests cover presentation decisions;
rendering, large-font layout and TalkBack still require checks on the built app.

## Local prerequisites

Use JDK 17, Rust 1.90.0, Android SDK Platform 35 and NDK **27.2.12479018**.
The project pins Gradle 8.11.1, AGP 8.8.2 and Kotlin 2.1.20. Set `ANDROID_HOME`
to your SDK and `ANDROID_NDK_HOME` to that NDK directory; accept SDK licenses.
Native llama builds also need CMake, a C++ toolchain and libclang.
The version and APK-validation helpers require Python 3.11+.

From the repository root:

```sh
rustup target add aarch64-linux-android armv7-linux-androideabi x86_64-linux-android
cargo install --locked cargo-ndk --version 3.5.4
```

## Local builds

From `apps/android/`, start with the deterministic stub:

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=stub \
  :app:testDebugUnitTest :app:assembleDebug :app:lintDebug
```

The native backend is the Gradle default (`llama`), selectable explicitly:

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=llama :app:assembleDebug
```

Build and test the native path with the NDK and API matching the app's Gradle
configuration, then verify it on target hardware. Stub checks do not cover
native generation or loading. Check RAM/disk before native builds and model
acquisition.

Gradle builds a host library for metadata, generates Kotlin bindings with the
workspace's bindgen shim, and cross-compiles Rust for arm64-v8a, armeabi-v7a and
x86_64. Generated bindings live in `app/build/generated/uniffi`; native outputs
live under `app/build/generated/jniLibs`, separated by backend and ABI set. The debug APK is under
`app/build/outputs/apk/debug/`. Keep generated files out of source control.
The [BitNet reasoner pilot](../../docs/BITNET-PILOT.md) uses the opt-in
`bitnet` feature on ARM64. Its setup checks the model
engine before a download.

For a smaller development build, select supported ABIs explicitly:

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=llama \
  -Ptrollm.androidAbis=arm64-v8a :app:assembleDebug
python3 ../../scripts/check-android-apk.py app/build/outputs/apk/debug/app-debug.apk \
  --backend llama --abi arm64-v8a
```

Omitting `trollm.androidAbis` for `llama` or `stub` retains all three ABIs; the APK checker also defaults
to all three. Repeat `--abi` to validate a selected subset. The packaged ABI set
must match, including each bridge and the native C++ runtime when using llama.
Set `-Ptrollm.buildRoot=/path/to/builds` to place Gradle outputs elsewhere (a
relative path is resolved from `apps/android/`); the app outputs then live under
`<buildRoot>/app/`. Cargo's resolved `target_directory` controls both the host
build and bindings lookup, including relative `CARGO_TARGET_DIR` values from the
repository root. Native CMake concurrency defaults to two and respects an
explicit `CMAKE_BUILD_PARALLEL_LEVEL`. These controls do not change CPU instruction
requirements or establish device acceptance.

Local debug builds use the developer’s Android debug signing key.
Release builds require all four explicit signing inputs below. The legacy
`TROLLM_DEBUG_KEYSTORE_PATH` affects debug builds only. Create your own private
keystore once, outside the checkout; `keytool` prompts for its password:

```bash
keytool -genkeypair -keystore /secure/path/trollm-release.jks \
  -alias trollm-release -storetype JKS -keyalg RSA -keysize 3072 -validity 10000
export TROLLM_RELEASE_KEYSTORE_PATH=/secure/path/trollm-release.jks
export TROLLM_RELEASE_KEY_ALIAS=trollm-release
read -r -s -p 'Keystore password: ' TROLLM_RELEASE_STORE_PASSWORD; echo
export TROLLM_RELEASE_STORE_PASSWORD
export TROLLM_RELEASE_KEY_PASSWORD="$TROLLM_RELEASE_STORE_PASSWORD"
```

The example uses the same key/store password; set `TROLLM_RELEASE_KEY_PASSWORD`
separately if your keystore uses a different key password. Back up the key
securely and keep its identity for future updates. A build signed by your own
key cannot update an installation signed by another publisher. Set
`ANDROID_NDK_HOME` to the installed NDK 27.2.12479018 directory. From
`apps/android/`, with these variables set:

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=llama \
  -Ptrollm.androidBuildType=release --init-script ../../scripts/android-sbom.gradle \
  :app:exportAndroidSbom :app:exportAndroidNotices
python3 ../../scripts/android/make_apk_notices.py \
  --android-inventory app/build/reports/android-notices.json \
  --ndk "$ANDROID_NDK_HOME" --backend llama \
  --output app/build/generated/third-party-notices/assets
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=llama \
  -Ptrollm.androidBuildType=release \
  :app:testReleaseUnitTest :app:assembleRelease :app:lintRelease
cp app/build/generated/third-party-notices/assets/THIRD_PARTY_NOTICES.txt \
  app/build/outputs/apk/release/THIRD_PARTY_NOTICES.txt
cp app/build/generated/third-party-notices/assets/third-party-manifest.json \
  app/build/outputs/apk/release/third-party-manifest.json
```

After building, clear the passwords from your shell:

```sh
unset TROLLM_RELEASE_STORE_PASSWORD TROLLM_RELEASE_KEY_PASSWORD
```

Keep signing files and credentials out of source control, logs and reports.

The non-debuggable APK is under `app/build/outputs/apk/release/`. Gradle reads
the version and Android update code from the root Cargo manifest through
`cargo metadata --no-deps --offline --locked`. The generated notices are included in the
APK and copied beside it for build verification after assembly, which recreates
the APK output directory. Future releases distribute the notices inside the APK
under the [three-upload policy](../../docs/VERSIONING.md#android-release-uploads).
The collector follows bounded parent-POM chains for
inherited Maven licenses and records the declaring POM's coordinates. If using
`trollm.buildRoot`, adjust the generated-asset and report paths accordingly.
Build checks and the historical phone observations retain their separate scopes.

Run only flows from authors you trust. Bundles are not publisher signed and
can request remote tool calls that read, send or change data using granted
service access. See the [security policy](../../SECURITY.md) before importing
third-party flows or sharing local logs.

## Manual runtime setup

**Manage flows → Import flow file** opens the Android file picker. A flow bundle is an uncompressed
ustar archive with a `trollm.flow-bundle.v1` manifest, file paths and SHA-256
hashes. Parsing and hashes protect integrity relative to that manifest; they do
not establish publisher identity. A general author-facing packing command is
not supplied; the Python smoke fixtures are test-only bundles.

The runtime stores bundles, runs and legacy model slots under app-private
`filesDir/trollm/`. A pinned setup descriptor enables model preparation.
Models transfer sequentially through DownloadManager; the app verifies their
size/SHA-256 and publishes immutable hash-named files in app-specific external
storage. Rust rehashes weights before native loading. Advanced per-flow settings
can override model identities/settings and MCP endpoints or restore the pinned defaults;
effective model paths/settings are saved per run for cold resume.

A flow can select a public MCP service with an explicit `"auth": "anonymous"`
connection in its setup. **No sign-in required** shows the destination before
Start. The worker uses that fixed HTTPS endpoint without an account on Start and
cold Resume. To move a reviewed public read to another service, discover it at
the new address and import the newly derived bundle. [Review a tool connection](../../integrations/mcp/README.md)

Legacy `models/<slot>.gguf` plus matching `models/<slot>.gguf.sha256` remain
supported. Manual Bearer tokens are captured per gateway. OAuth runs retain the
same grant and endpoint through refresh and cold resume; logout or a replacement
login cannot silently switch their account. Actual refresh, download
transfer/recovery and physical arm64 acceptance remain open. The emulator login and native browser result above establish only their
recorded scope.
Never put credentials in a flow bundle.

## Android-installed additional CAs

Android HTTPS connections, including model downloads through DownloadManager,
trust system roots and CAs installed by the user or device administrator. This
applies to both debug and release builds. Normal certificate-chain and hostname
verification remain enabled; no deployment certificate is embedded in the APK.
This deliberately trusts all CAs in the device user's CA store.

Install an approved CA through Android Settings → Security & privacy → More
security settings → Encryption & credentials → Install a certificate → CA
certificate (labels vary by Android version). Check Trusted credentials → User,
then restart trollm. Root access and system trust-store changes are unnecessary.

The app setting does not change the separate browser's trust policy or Android's
OS connectivity validation. A queued download waiting for network validation
has not reached its TLS check yet. Rust MCP uses the separate mechanism below;
Android user-store certificates are not automatically copied into Rust.

## Optional additional MCP roots

On a build supporting optional roots, an operator may supply approved CA
certificates in app-private `files/trollm/trust/mcp-roots.pem` (maximum 128 KiB).
Missing means the default Mozilla roots. Present empty, unreadable, malformed
or oversized input fails closed. New runs/gateways read the file once; existing
runs keep their captured configuration. The additional roots apply to all MCP
endpoints in this app, with normal hostname and signature verification.

This is manual developer/admin setup with no UI, separate from the Android OS
trust store. No deployment CA is embedded in the APK, flow bundles or curated
source; synthetic roots are test fixtures. For a
supporting debug APK, specify the operator's ADB server socket and device serial:

```sh
ADB_SERVER_SOCKET="$TROLLM_ADB_SERVER_SOCKET" adb -s "$TROLLM_DEVICE_SERIAL" \
  shell run-as com.trollm.app mkdir -p files/trollm/trust
ADB_SERVER_SOCKET="$TROLLM_ADB_SERVER_SOCKET" adb -s "$TROLLM_DEVICE_SERIAL" \
  exec-in run-as com.trollm.app tee files/trollm/trust/mcp-roots.pem.tmp \
  < /path/to/operator-ca.pem > /dev/null
ADB_SERVER_SOCKET="$TROLLM_ADB_SERVER_SOCKET" adb -s "$TROLLM_DEVICE_SERIAL" \
  shell run-as com.trollm.app chmod 600 files/trollm/trust/mcp-roots.pem.tmp
ADB_SERVER_SOCKET="$TROLLM_ADB_SERVER_SOCKET" adb -s "$TROLLM_DEVICE_SERIAL" \
  shell run-as com.trollm.app mv files/trollm/trust/mcp-roots.pem.tmp \
  files/trollm/trust/mcp-roots.pem
```

The temporary file is installed atomically. Removing `mcp-roots.pem` restores
default Mozilla roots for new runs.

Use a PEM approved for your deployment, then start a new run. This setup does
not establish authenticated MCP acceptance until the actual request succeeds.

See [current architecture](../../docs/ARCHITECTURE-ANDROID.md),
[product direction](../../docs/PRODUCT-PLAN.md) and
[contributor checks](../../CONTRIBUTING.md). Emulator passes do not replace
interruption/recovery, signed-release update or physical arm64 evidence from the
actual installed APK.

Live screen/service polling uses the bounded `observe_run` projection rather
than rereading the whole journal. Technical history shows an omission notice
when older lines are evicted; the authoritative journal remains on disk.
The strict bridge read APIs and conservative resume rules are unchanged.
[Measurement contracts](../../docs/amazon-generalization/PERFORMANCE.md) explain
correlation, optional timings and offline numeric summaries.

## Private selected-start failure custody

The private selected launcher retains a closed `nativeCause` from the typed
UniFFI selected-start error and a genuine allocated run ID when one exists.
Raw native exception text, credential values and source input are not copied
into that result. An allocated directory is not a worker binding or an inactive
acknowledgment. A failed or lost start remains UNKNOWN until actual supported
worker reconciliation establishes otherwise; it must not be resent.

Original admitted input, admission receipt, source association and effective
configuration are saved before installation binding. A bounded
`selected-start-failure.json` can retain the bind refusal, with explicit unknown
effect disposition and no inactive acknowledgment. The host launcher retains
available original request/result and run-side files in `partial-start-custody`
before cancel/readback can consume its existing cleanup interval. Its index is
always partial and is neither a completion binding nor an API report. Missing
files remain missing; it never creates a snapshot, journal, report or input sidecar
to repair an earlier run. Preserve the full original run directory separately,
including calibration files, before retiring a temporary device.

Custody reads require the selected ADB transport's `shell_v2` capability and
non-PTY `shell -T` remote status, followed by strict single-file archive framing.
Remote error text is never recognized by a text pattern or relabeled as a file.
Failed bounded stdout/stderr stay private diagnostics with explicit missing
members. Arbitrary binary file contents are preserved unchanged. The original
request also selects its invocation claim, whose bytes must equal the original
request hash. An index describes selected app-root members, not a whole run or
whole app tree. Both frame-owned and legacy flat cursors must join original,
contiguous same-run journal commitments; conflicting duplicates refuse.

Clock acquisition retains its request and actual sent endpoint before network
I/O. Bounded original response bytes, HTTP metadata and actual received endpoint
are kept before parsing or association validation can refuse them. Partial reads
remain partial. Closed categories distinguish connection, request, HTTP, body,
hash, format, association and custody failures without exposing credentials or
guessing TLS versus DNS from exception text. These new records do not diagnose
an earlier attempt retrospectively. Selected calibration files are copied with
other original custody when a genuine run ID exists; this does not replace the
separate full original tree capture or renew authority.

## Portable starter sources

Bundle text sources under `flows/` use LF through `.gitattributes`; archives remain
binary. `scripts/android/bundle_paths.py` serializes relative filesystem paths as
portable archive names, rejects escapes and duplicate names, and reads exact source
bytes. It does not rewrite content, normalize a supplied unsafe archive name, or
repair a setup checksum pin. Static and discovered input lists follow the same rule.

Run `python3 scripts/android/make_starter_bundles.py --check` after changing sources.
The helper tests build every existing starter with both Windows and POSIX path
objects and compare the actual archive bytes. This covers path construction on a
host; it does not claim an actual Windows build or Android installation test.

New literal text lookup and optional repeated numeric ordering keys require native
code containing those capabilities. Importing a flow alone cannot upgrade an older
APK. Existing exact lookup and strict numeric ordering remain the defaults. Follow
[product versioning](../../docs/VERSIONING.md) when distributing new APK bytes;
source-only backports do not allocate a new app build identity.

## Diagnostic APK

The private RC appears as **trollm Diagnostics RC**. Its stable package ID,
`com.trollm.app.diagnostic.rc`, gives it its own run history and model store
alongside the earlier lab and Replay Trial apps. On first use, choose a bundled
flow and prepare its suggested models in the RC app.

Build and sign this internal APK with the SDK and explicit release-signing
inputs above. It has arm64-v8a
libraries, API 33 minimum, a non-debuggable release build with R8 optimization,
and the real BitNet and ordinary llama.cpp engines. The RC OAuth redirect is
`com.trollm.app.diagnostic.rc://oauth/callback`.

Use the previous release commands with `-Ptrollm.diagnostic=true
-Ptrollm.rustFeatures=bitnet -Ptrollm.androidAbis=arm64-v8a`; also pass
`--backend bitnet` when generating notices. After assembling, check the APK
with `apksigner verify` and `aapt dump badging`. The APK should report only arm64-v8a, and the app should use the diagnostic package ID.

Reserve the handset's first RC installation for its permanent-signed APK.
Use `apksigner verify --print-certs` to compare certificates before updating it
in place. Keep the earlier installations to reopen their existing runs there.

## Run evidence on Android

The ordinary **trollm** app and **trollm Diagnostics RC** both support
opt-in run capture, handset measurements, local model-call replay and
reviewed export. Each app uses its own models and run history.

For your own run, choose **Save extra run details → Measurements and text**
before **Start run**. Reopen the completed run from **Run history**. Under
**Saved run data**, tap **View prompts and replies** and select a prompt.
**Run this prompt again…** opens the settings. Tap **Run again** to generate
another reply using the original local model and saved input. Tool actions
stay off. This comparison has no independent reference answer.
[Improve a flow with run evidence](../../docs/DIAGNOSTIC-AND-HOSTED.md)

For a reviewed set from a workstation, copy the JSON from the preparation
command to **Downloads** on the phone. On the matching verified model's
setup card, tap **Run prompts from a file…**, then **Choose file**. Check
the settings, choose what to save, and tap **Run saved prompt** or **Run
saved prompts**. Open **Manage flows → Prompt reruns** to inspect, save
or delete a completed session. [Prepare a file on the workstation](../../integrations/evidence/replay/README.md#run-saved-calls-on-a-diagnostic-phone)

**Save extra run details** defaults to **Off** at each Start and cold
Resume. **Measurements only** keeps timing, device readings and identifiers.
**Measurements and text** can also include prompts, replies and tool results.
The bundle's optional root setup
field `diagnosticCapture` caps this choice at `off`, `receipts` or
`content`. A held worker keeps its current consent while paused. A restarted
app needs explicit Resume. Neither the flow setup nor a saved run can enable
capture or choose an export destination. In a diagnostic lab build, an authorized computer recording a system trace
can collect model phase names and temporary IDs during a consenting worker.
[Android lab traces](../../integrations/evidence/ANDROID-PERFETTO.md)

The **Saved run data** section shows checkpoints created by the real worker.
A run keeps the latest completed diagnostic checkpoint, keyed by run and
worker UUID; the app retains up to 12 reports. Reports are replaced only by a
subsequent opt-in checkpoint for that run, and the panel can delete a stopped
worker's capture. The in-memory portion since a checkpoint is lost on hard
process termination. The service samples process PSS in KiB and Android's
thermal status at a nominal one-second interval. Available hardware readings
also include battery temperature, current and voltage and Android's thermal
headroom estimate. A short run may have no samples. Treat PSS as a process
sample and thermal status as an Android category. The report leaves unmeasured
model phases null.

The default receipt export includes numerical timings, model and flow pins,
the base APK checksum, software/SoC identity, original model event sequence
and digest, and hashes of content. The content option retains at most 32
whole requests inside a 256 KiB text budget. The preview includes the retained
model capture and bounded copies of the worker's main and proxy journal
intervals, with original event sequences and hashes, omitted-record counts
and explicit coverage status. Each checkpoint freezes the interval that
worker was authorized to capture. It filters recognized credential fields and recognizable
credential text, and marks any altered capture as redacted. Read the preview
before sharing. Arbitrary secret text in a prompt, user input or tool response
may not be recognizable. Android share or the file picker leaves the exported
copy in the selected destination's custody.

**Device measurements** shows measured process CPU time, memory and system
pressure, thermal state and the battery counters available to Android. In **trollm Diagnostics RC**, open a verified model in **Setup details →
Check this model** for a separate bounded comparison. It creates a separate tool-free run with the selected local weights.
[Hardware profiling and timing boundaries](../../integrations/evidence/ANDROID-HARDWARE-PROFILING.md)

An operator can configure a separate HTTPS evidence receiver and its bearer
token in **Saved run data → More saved data options**. The app stores the token in its encrypted vault.
Preview the intended export, check the displayed byte count and origin, then
select **Send**. An explicit reviewed content export can also be sent. The app
uses the export's SHA-256 as its storage key and disallows redirects. After
acceptance, choose a separate MLflow delivery or, for a reviewed case pack,
a new EvalHub evaluation when the receiver enables it.

### Import a measured Genie device profile

Use a separately provisioned device-qualified model and QAIRT runtime to
measure the phone. In the diagnostic app, open **Manage flows → Genie device
profile**. Use **Choose verified envelope** and then **Verify original
profile** to select the two local files. The app verifies the original
SHA-256 and the reported measurements and matches the manufacturer, SoC,
model, Android API and firmware build against this phone. It saves the
verified envelope on the device and displays Genie's metrics in their
original units with the QNN HTP configuration. Confirm hardware residency
independently on the physical target.

Review the saved profile, then choose **Save file**, **Share profile** or
**Send profile…** to a configured evidence receiver. After a successful
send, **Queue MLflow metrics…** requests a separate delivery.
[Qualcomm profile handoff](../../integrations/evidence/GENIE-PROFILE.md)

### Install private model weights from a file

In the diagnostic APK, open the flow’s setup, expand the model details, and choose
**Use local GGUF** for the missing slot. Select the approved file with Android’s
document picker. The app streams the selected bytes into its own model store,
checks the file size, GGUF header and full SHA-256 against the installed flow,
and records the same local readiness receipt used for a download. A failed
import preserves a previously installed model. This supports an offline or
privately transferred candidate without placing an access token in its bundle.

### Segmented local capture for longer runs

Choose **Measurements only** or **Measurements and text** before Start or
cold Resume. The bundle may cap the choice. **Off** is the default. A held
worker keeps its original choice on warm Resume. Each cold reconstruction
has a separate worker identity and consent boundary.

The app also writes bounded app-private segments while an opted-in
worker runs. The standard diagnostic preview and export retain their existing
format and limits. The **Segmented diagnostic archives** panel lists the
available stopped workers, including an interrupted worker that committed
segments before its last ordinary checkpoint.

After choosing a capture level, tap the **Compact** selector by **Archive
budget** to see the size limits and choose **Compact** or **Extended**.
Compact is the default for each new worker. The storage selection belongs to the
operator.

| Stream | Consent | Compact | Extended |
| --- | --- | --- | --- |
| Receipts | Receipts or content | 1 MiB | 4 MiB |
| Effective prompts, grammar, stops and responses | Content | 2 MiB | 32 MiB |
| Redacted main journal records | Content | 1 MiB | 16 MiB |
| Redacted proxy journal records | Content | 1 MiB | 12 MiB |

Each part is at most 256 KiB. The app admits at most 12 worker archives with
at most 192 MiB in combined stream reservations. Delete an older saved run's
diagnostics to free its slot and reservation. The preview shows the actual
storage use and selected limit. When a stream exhausts its
quota, the manifest reports omissions and the last observed sequence. It also
records the independent main and proxy consent watermarks. An unavailable
starting watermark leaves its stream empty. The source journal stays in its
original format. The post-append observer saves the rendered request sent at
the executor boundary, with the generation bounds from the model-call receipt.
Model adapters may further bound context or time within a call.

Open the archived worker when the run has no active worker. Review its manifest, omission counts and individual parts. **Save all as ZIP** streams that worker’s complete retained archive to the file you select. Content captures can include prompts, replies and tool observations. Each part is checked against the reviewed manifest while writing. You can also save one file at a time. On a workstation, unpack and verify a ZIP into a new private directory.

```sh
python3 scripts/android/unpack_diagnostic_archive.py worker.zip --output private-worker
```

A hard stop retains the last committed segment prefixes. The exported manifest
marks a worker that did not checkpoint as interrupted. A missing part or a
changed committed prefix fails verification. A truncated, uncommitted suffix
does not enlarge the reviewed scope. A later worker cannot append to the older
worker's archive.

Run the offline verifier with the manifest. If you have the original private
journals, provide one or both paths to verify the exact original record hashes
as well. Keep those journals local.

```sh
python3 scripts/android/verify_segment_archive.py /private/worker/manifest.json
python3 scripts/android/verify_segment_archive.py /private/worker/manifest.json \
  --main-journal /private/original/events.jsonl \
  --proxy-journal /private/original/proxy.events.jsonl
```

The verifier reports counts, omitted records, integrity failures and the number
of unredacted requests joined to numerical receipts. Its output contains no
prompt, response, or journal text.

### Reviewed cases on a phone

Generate both installable archives on a workstation from one reviewed
`trollm.case-pack.v1`. The default uses eight independently labelled,
tool-free disambiguation cases. Use `--cases /path/to/reviewed-cases.json` for
another reviewed pack of at most 32 cases.

```sh
python3 integrations/evidence/examples/disambiguation/make_bundle.py \
  --android-candidate qwen /tmp/qwen-candidate.tar
python3 integrations/evidence/examples/disambiguation/make_bundle.py \
  --android-candidate bitnet /tmp/bitnet-candidate.tar
```

Supply the printed archive checksum in **Import flow file** when choosing a
reviewed candidate. A setup model URL of `urn:sha256:<model SHA-256>`
selects the required local file. In the diagnostic app, choose **Use local
GGUF** and provide the reviewed bytes. The app checks the exact file size
and SHA-256 without making a download request. Complete flow setup and run
with your chosen capture level. The reference answers
stay in the original pack. A diagnostic receipt identifies a model call's
case and finish outcome and retains the whole requested case set so omitted
attempts can be counted. Preserve both exports and their shared case pack
when scoring. Alternate candidate order and record the Android thermal status
before and after runs on the same physical device.

For an exact candidate comparison, use a distinct private diagnostic alpha
version and Android update code from the workspace version metadata. Build it
in an isolated SDK environment using the diagnostic ARM64 BitNet release
recipe above. Check the signed package ID and certificate, version, ARM64 ELF
libraries, notices and APK SHA-256. [Diagnostic APK build](#diagnostic-apk)
After importing and running the reviewed bundle, its checkpoint
`installationSha256` should match the candidate handoff. Check the full
installation, model and recorded request bounds with the scorer’s
`--handoff` option. Earlier entry-plan-only reports remain usable with
`--pack`. [Android evidence projection](../../integrations/evidence/README.md)
