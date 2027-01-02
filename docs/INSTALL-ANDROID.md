# Install trollm on Android

In trollm 2.6.0, choose **Manage flows → Create from example** to edit
and try a personal flow on the phone. The editor and Perfetto viewer come
with the APK and open offline on first use. **Manage flows → Import flow file**
continues to accept bundles from the browser editor or another computer.
A flow that needs an absent model still requires its verified download.
[Edit and try a copy](FLOW-EDITOR.md)

Start with **Summarize text** on an Android 13 or newer phone. Download the
model once, then try a short note offline. Sharing from another Android app
and recording tool results for replay require trollm 2.1 or later.

## Choose your APK

On Android 13 or later, get trollm from [Google Play](https://play.google.com/store/apps/details?id=com.trollm.app)
or [Xiaomi GetApps](https://global.app.mi.com/details?la=en_US&id=com.trollm.app).
You can also use the [signed APK on GitHub](https://github.com/e2llm/trollm/releases/latest).
Model files download separately.

| What’s on your phone | What to do |
| --- | --- |
| No installation | Choose **Install** in your store or open the downloaded APK. |
| trollm 2.5.0 or later | Keep it installed. Tap **Update** in your store when offered, or [verify the direct APK](#verify-the-download), open it and choose **Update**. |
| trollm 2.4.1 or earlier | Before switching to a store, install [the project’s 2.5.0 APK](https://github.com/e2llm/trollm/releases/download/v2.5.0/app-release.apk) over your existing copy. Tap **Update** and check your library. You can then use a higher version from the store or update with the latest direct APK. |

The signing certificate changed in 2.5.0. The direct 2.5.0 APK carries
the signed history linking both certificates. Installing it first lets
an older installation move to the new certificate and keeps your data.
Store builds may carry only the new certificate. Availability and update
timing vary by store and region.

After updating, check **Settings → About trollm** and open a saved run
in **Run history**. For 2.6.0 the update code is 96. Version 2.5.2 uses 95.

If Android refuses the update, keep the app installed and
[check the download and signer](#verify-the-download). Uninstalling
deletes local models, flows and run history.

To install directly, expand **Assets** in the
[GitHub release](https://github.com/e2llm/trollm/releases/latest)
and download `app-release.apk`. Open it and tap **Install** or **Update**.
If Android asks, allow installation from the browser or file manager you
used. Keep Play Protect enabled.
[All releases](https://github.com/e2llm/trollm/releases)

Open **trollm** from the launcher. Look for the pink, furry mascot with
two lime eyes. Android can tint it when themed icons are enabled.
From 2.5.2, **Settings → About trollm** shows the installed version, update
code, build type and source revision. In 2.5.0 look under **Manage flows**. Use **Copy build details** when reporting
an issue with that installed build. Older APKs also show their version in
Android's **App info**.

## Choose a language

Open **Settings → Language** from the flow library. Choose
**Follow system** or select a language by its own name. The Android
interface has 29 language choices, including Japanese. You can also
change the app language in Android's settings. The choice is available
offline and applies to this Android profile.

Your instructions, imported files, previous results and downloaded models
stay the same. From 2.5.2, the embedded Flow Editor follows the app
language. The full Perfetto viewer uses English. Some models handle a
language better than others.
Try a short note with a known answer before relying on a result.

## First run

1. Open **trollm**. In **Flow library**, tap **Open flow**
   on **Summarize text**. The card tells you the size of the first model
   download and whether the flow needs an account.
2. Tap **Use editable example**, paste a passage you know, or use this reminder.
   “The library workshop is on Saturday at 10 AM. Bring a sketchbook. The
   room has moved from the lobby to Studio 2.”
3. Tap **Download model**. The starter offers a 533 MB Qwen model and shows
   how much room it needs to finish the download. Wi-Fi is a good choice.
   **Allow metered data** lets you use a metered connection if you choose.
   Wait for the app to verify the file.
4. Tap **Start run**. Follow the current step, then read the answer. For the
   workshop note, check that the summary kept the time and the new room.
   **Copy answer** puts the result on your clipboard. Open **Run history**
   from the library whenever you want to read it again.

On first model use, review the model warning. You can cancel
without starting a run. A workflow made entirely of direct tools can
run without downloading a model. To check performance instead, choose
**Benchmark this phone**. The [Summary-30 guide](SUMMARY-BENCHMARK-ANDROID.md)
explains the separate downloads, battery checks and local export.

<p>
  <a href="screenshots/android/02-prepare-flow.png"><img src="screenshots/android/02-prepare-flow.png" width="185" alt="The workshop note on the setup screen"></a>
  <a href="screenshots/android/04-completed-report.png"><img src="screenshots/android/04-completed-report.png" width="185" alt="The resulting local Qwen summary, ready to copy or share"></a>
</p>

In 2.1, try the same flow from a notes app. Select a passage, tap **Share**,
choose trollm, then **Summarize text**. You can edit the imported passage
before tapping **Start run**. At the end, **Share result** opens Android’s
chooser. The **Color theme** icon beside **Manage flows** lets you choose
**Light**, **Dark** or **Use system theme**.
[See the theme picker](screenshots/android/06-theme-picker.png) · [Share from another app](ANDROID-FLOW-SHARING.md) · [Try a different model](SUPPORTED-MODELS.md)

For a second example, choose **Check a total**. Enter “Two items cost 39.99
and 40.10” and a separate budget of `80`. The model picks the two prices.
The phone’s calculator adds them and compares the saved total with your budget.
Look for `80.09` in the report. [Follow the calculation](LEARN-TROLLM.md)

To try a different engine, import the small BitNet example on a 64-bit phone.
Its first run offers the verified weights as a separate download.
[Run BitNet on Android](BITNET.md#try-it-on-android)

### Open a note from a file

In **Summarize text**, tap **Open a .txt file**. Choose one short plain
text note saved as UTF-8. The starter accepts 8,192 bytes. If a file is
too long, shorten it yourself. The app never silently takes the first part.

Read the preview. **Use as text** replaces the input field. Cancel to
keep your previous text. You can still edit the note before **Start run**.
The file picker may contact your storage provider. For a fully offline
exercise, choose a file already on the phone and prepare the model first.
[More about sharing notes](ANDROID-FLOW-SHARING.md#use-a-note-as-text)

## Make and try your own flow

Choose **Create from example**, then **Make a copy** under Summarize text.
Edit the name and the instructions, and preview them with a sample note.
Choose **Try on this phone**. Review the candidate's exact revision, model,
permissions and changes in the native dialog. Select **Install and open setup**,
enter the real input, and choose **Start run** when ready.

Open the result later from History and choose **Edit this revision** to
continue from its original version. The first installed copy becomes active.
Later copies retain the earlier default until you choose **Make active** under
**Revisions** in the library. You can also publish a revision in a personal
self-hosted workspace and retrieve it through **Manage flows → Send to phone**.
[Change a prompt and run it again](FLOW-EDITOR.md) · [Pair a personal workspace](PERSONAL-PAIRING.md)

## Browser workflows

Choose the bundled **Browse and summarize** flow to ask about a web page. In
its connection setup, tap **Sign in with browser**. Open the E2LLM extension
in the browser that should visit the page and connect it to **the same
account**. That browser can be on your computer. Enter its name or ID, the
page URL and an optional question on the phone, then start the flow.
[Connect the browser extension](https://e2llm.com/start/)

Before starting, choose **Check connected tools** under **Before you run**.
This asks the selected service which tools your account can see and checks
their definitions against the flow. It can refresh sign-in. It sends no
workflow input and runs no business tool or model. If a tool is missing,
check the connection and account. If its definition changed, review the
change before updating the flow. Repeat the check after switching accounts.
[What the results mean](../integrations/mcp/README.md#check-connected-tools)

To use the Amazon example, download its `.tar` bundle, open **Manage flows
→ Import flow file**, choose the file and tap **Open this flow**. Use the
example’s instructions for the intended tab and cart. The bundle, its model
settings and both recorded runs are available together.
[Amazon example and run logs](../examples/run-342/README.md)

<a id="try-a-saved-prompt-again-in-v2"></a>

## See where a run spent time

Choose **Save extra run details → Measurements only** before starting.
When the worker stops, open its entry in **Run history**. In 2.4,
**View timeline** opens a compact native summary and **View in Perfetto**
opens the detailed viewer inside the app. These controls are also available
for recorded prompt reruns. Rotate the phone to see more of the time axis.
Use **Save Perfetto trace…** to keep the full recording for another viewer.
An older 2.2 or 2.3 APK can save the file for inspection elsewhere.
[Inspect a timeline and its coverage](PERFETTO.md)

## Try a saved prompt again

Before starting a summary, open **Save extra run details** and choose
**Measurements and text**. It keeps the model’s input and reply for that
worker. Leaving the setting **Off** still gives you the usual result and
run history.

Open the completed run and choose **Saved run data → View prompts and
replies → Prompt 1**. Tap **Run this prompt again…**, review its settings
and tap **Run again**. Compare the new answer with the original. Find the
rerun later under **Manage flows → Prompt reruns**.

To save or share evidence, choose **Export run data…**, select the details
you need, then tap **Preview export**. Read that preview before choosing
**Save file** or **Share…**. Tool arguments, replies and device measurements
can contain private information. To try a changed flow against its earlier
tool results, turn on **Save tool calls and results** before the source run.
[Your data on Android](ANDROID-DATA.md) · [Replay recorded tools](RECORDED-TOOL-REPLAY.md)

## Updates and diagnostics

**Android says “App not installed.”** Check the file you opened. A handset
needs a signed APK. An AAB or a file ending in `-unsigned.apk` is a publisher
input. For an update, Android checks the package and signing identity,
including a verified signing history if the key changed. The public
Android package is `com.trollm.app`. Keep any
installation that holds runs or models you still need while you check the
download and its signing certificate.

**A download is waiting.** Reconnect to unmetered Wi-Fi or choose **Allow
metered data** for this download. The app blocks roaming transfers. Compare
the free-space figure on the setup screen with the space on your device.

**Android stopped a run.** Open it in **Run history**. If it shows
**Interrupted**, tap **Resume saved run**. A new worker starts with extra
capture off. If a tool may already have changed a remote cart or record,
check that destination before trying the write again. **Troubleshooting**
shows the recent activity and identifiers you can include in a report.
For a measured run, **Saved run data → Reproduction details** shows the
captured build and model digests, flow installation and capture level when
available. Unknown fields in an earlier recording remain unknown.
[Report a problem](../CONTRIBUTING.md) · [Report a security issue privately](../SECURITY.md)

### Camp sign-in stops before the browser opens

If Android says it could not verify the return link, keep trollm installed.
Camp’s management pages can open in a browser even while sign-in is
blocked. Sign-in also needs Android to confirm that `camp.trollm.im` can
send you back to trollm.

1. In Android’s **App info** for trollm, open **Open by default** and
   turn on **Open supported links**. Selecting the domain by hand does
   not complete Android’s verification.
2. For a direct installation, go online and open `app-release.apk`
   again from **Downloads**. You can also get the
   [latest APK](https://github.com/e2llm/trollm/releases/latest)
   and [verify it](#verify-the-download). For a store installation, look
   for the update in that store. Choose **Update**. If Android offers
   no update or asks you to uninstall, stop. Keep your app data.
3. Wait a couple of minutes. In trollm choose **Benchmark this phone →
   Check contribution access → Sign in with browser**. You can try this
   without downloading models or sending measurements.

If the error persists, [report the problem](../CONTRIBUTING.md) with your
Android version and trollm version. Leave out login codes and browser
return URLs. [Android can cache the previous verification result](https://developer.android.com/training/app-links/verify-applinks#digital-asset-links-update-latency).

## Verify the download

For the public release, put `app-release.apk`, `build-info.json` and
`SHA256SUMS` from the same release in one directory. Run the check in that directory.

```sh
sha256sum -c SHA256SUMS --ignore-missing
```

Look for `OK` beside both the APK and the build identity. Older releases
may supply `app-release.apk.sha256` instead. In that case, run
`sha256sum -c app-release.apk.sha256`.

With Android SDK Build Tools installed, check the public APK’s signing
certificate as well.

```sh
apksigner verify --verbose --print-certs app-release.apk
```

For a direct upgrade from 2.5.0 onward, check the signing certificate and
its link to the previous one. Android 13 and later use this SHA-256 fingerprint.

```text
7e18b102c917baffc27293813c2759e9eb48f69c25b8ef3d7297ca0afd2ea97b
```

```sh
apksigner lineage --in app-release.apk --print-certs
```

The certificate SHA-256 for the public releases from 1.0.0 through 2.4.1 is
`e34115258267beec63ff83eaf2b8cb51767a3f3b71f42cfcd3570c99ce2dc7a8`.
Compare the active certificate with the verification information for the
exact release you downloaded. If an update is refused, keep the installed
app while you check the upgrade path. Uninstalling removes local history,
connections and downloaded models.
The checksum identifies the bytes you downloaded. The certificate identifies
the key that signed them. [Android app signing](https://developer.android.com/studio/publish/app-signing)

## Read the APK notices

The APK includes the licenses and dependency manifest. To read them on a
computer, extract these two files.

```sh
unzip app-release.apk assets/THIRD_PARTY_NOTICES.txt assets/third-party-manifest.json
```
