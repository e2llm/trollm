# Install trollm on Android

Open the [latest release](https://github.com/e2llm/trollm/releases/latest) and
download `app-release.apk` from **Assets**. If that release has no APK, choose an
Android release with the APK in its assets. [All releases](https://github.com/e2llm/trollm/releases)

Open the APK on an Android 13/API 33 or newer device. Allow your browser or file
manager to install it when Android asks. Download the checksum and build
metadata from the same release. Model weights are downloaded separately.

The ordinary app is **trollm**, package `com.trollm.app`. An existing release
with the maintained certificate can update in place and keep its run history.
**trollm Diagnostics RC** is a separate private test app with its own storage.

## Verify the download

Put `app-release.apk`, `build-info.json` and `SHA256SUMS` from the same release
in one directory. On a computer with `sha256sum`, run this command in that
directory.

```sh
sha256sum -c SHA256SUMS --ignore-missing
```

Check that it reports `OK` for both `app-release.apk` and `build-info.json`.
The option skips entries for any other release assets you did not download.
If an older release supplies only `app-release.apk.sha256`, put it beside the
APK and run `sha256sum -c app-release.apk.sha256`. Check that it reports
`app-release.apk: OK`.

The release's `build-info.json` records the APK hash, source commit, version and
signing certificate under `certificateSha256`.

With Android SDK Build Tools installed, inspect the APK signature with:

```sh
apksigner verify --verbose --print-certs app-release.apk
```

The signer certificate SHA-256 must match the maintained release certificate:

```text
e34115258267beec63ff83eaf2b8cb51767a3f3b71f42cfcd3570c99ce2dc7a8
```

The checksum checks the downloaded bytes; comparing the signing certificate
checks continuity with this release identity.

## Read the APK notices

The full third-party notice text and its manifest are inside the APK. On a
computer with `unzip`, extract both from the downloaded APK without installing it.

```sh
unzip app-release.apk assets/THIRD_PARTY_NOTICES.txt assets/third-party-manifest.json
```

Some releases also provide separate copies of these files.

## First run

1. Open trollm and choose **Summarize text** or **Check a total**.
2. Enter the flow's input, or choose its editable example. Download the required
   model files shown on the same screen. Leave enough device storage for the
   displayed files and headroom, and wait for verification.
   Downloads use an unmetered network by default; the screen offers a metered
   network choice. Model preparation starts after an explicit Start or Resume.
3. Tap **Start run** when the prerequisites are ready. Check a total expects exactly two
   item amounts in the text plus a separate budget, for example “Two items cost
   39.99 and 40.10” and budget `80`.
4. Follow progress and read or copy the final report. The calculator evaluates
   the selected amounts exactly; selecting the intended amounts remains model
   work. The starter's budget comparison is an ordinary direct tool call.

These two starters need no browser or MCP account once their model files are
available. Local inference speed and available memory depend on the phone and
selected models. **Troubleshooting** shows recent activity and run identifiers.
Use **Manage flows** in the library for **Import flow file**, **Connections** and
**Moray source**. Returning from connection setup keeps the current flow draft;
opening a saved run observes it. **Resume saved run** is an explicit action.

## Try a saved prompt again in v2

1. Open **Summarize text**, enter a short note and prepare the model shown
   in the app. Under **Save extra run details**, choose **Measurements and
   text** for this run. The default, **Off**, keeps the usual answer and run
   history. Tap **Start run**.
2. Open the completed run from **Run history**. Tap **Copy answer** if you
   want the result on your clipboard. To see what the model received, open
   **Saved run data → View prompts and replies** and choose **Prompt 1**.
3. Tap **Run this prompt again…**, review the settings, then tap **Run
   again**. This generates a new reply on the phone. Find past reruns in
   **Manage flows → Prompt reruns**.

For a file, choose **Export run data…**, select what to include, and tap
**Preview export**. **Save file** opens the file picker. **Share…** lets you
choose a recipient. [Run data and device measurements](../apps/android/README.md#run-evidence-on-android)

## Browser workflows

**Browse and summarize** and the separately supplied
[Amazon v342 bundle](../examples/run-342/amazon-cart-v342.tar) use E2LLM to reach
a connected browser, which may run on another computer. Configure the browser
service and sign in through the connection setup before starting the flow.
Local inference does not make remote browser tools work offline.

Use **Manage flows → Import flow file** to import the v342 `.tar` file. Its source, model pins,
mission description and historical run evidence are in
[the example directory](../examples/run-342/README.md). Installing the app does
not install model weights or establish an E2LLM account/session.
Historical run instructions use the earlier **Install bundle** label for this
picker. The archived evidence and its checksums retain the original instructions.

## Updates and diagnostics

An ordinary Android update requires the same application ID and signing
certificate, plus a larger Android version code. The experimental APK68 used
for the archived v342 runs has a different recorded certificate and cannot be
updated in place by an APK signed with the maintained release certificate.
Do not remove an existing installation merely to bypass a signature mismatch:
that can discard its models, credentials and run data.

If Android stops the worker, reopen the same run from **Run history**. When
it shows **Interrupted**, tap **Resume saved run** to restore saved progress.
A new worker begins with capture Off. Check the destination of any uncertain
external write before taking further action. Report problems with the app version, flow identity and relevant reviewed
diagnostics, excluding credentials and account data. See [SECURITY.md](../SECURITY.md)
for private vulnerability reporting.
