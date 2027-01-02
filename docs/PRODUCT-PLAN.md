# Product direction and current work

Start with a short local summary, then change an instruction and compare
answers on the same note. The Android and Linux apps share the flow runtime.
Check the release notes for the features and device evidence in the APK you
download. [First run](INSTALL-ANDROID.md#first-run) ·
[Replay recorded tools](RECORDED-TOOL-REPLAY.md) · [Releases](https://github.com/e2llm/trollm/releases)

## Changes in the 2.5.2 source

[Desktop](../apps/desktop/README.md) and [Flow Editor](FLOW-EDITOR.md#choose-a-language)
offer the same 29 interface languages. Choose the globe in the browser.
The Android editor uses the language of the app. Flow prompts remain editable
and are never translated automatically. A model can support a different
set of languages.

In **Settings**, find **Language**, **Your data** and **About trollm**.
When a benchmark is stopping, wait for the current model work to return.
You can save an old result without re-running it after an app update.
[Contribution from a phone](SUMMARY-BENCHMARK-ANDROID.md#contribute-to-bench)
needs a compatible service and supported app build. Check the destination,
device details and preview before sending. A file comparison works without
sign-in.

## What you can do in 2.5.0

Choose the interface language in **Settings → Language**. Run
[Summary-30](SUMMARY-BENCHMARK-ANDROID.md) on a 64-bit phone and compare
the timing file privately in [Camp](https://camp.trollm.im/measurements/).
Use [Bench](https://bench.trollm.im/) to inspect the public lab results
and scoring methods. The app can [send a selected excerpt to support](ANDROID-DATA.md#report-an-answer)
after you review it. For an older Android installation, use the
[signed APK update path](INSTALL-ANDROID.md#choose-your-apk).

## Editing, running and timing in 2.4

Version 2.4 brings the [personal text-flow editor](FLOW-EDITOR.md)
to Android. Copy **Summarize text**, review the new revision and choose
**Install and open setup** before starting. Edit an exact saved revision
and compare its answer with earlier results from History. More advanced
graphs, tool permissions and structured input continue to use source
authoring.

Choose **Measurements only** to record the run, then open **View in
Perfetto** from its stopped history entry. The full viewer is packaged
in the APK and initializes on demand, including offline. Engineers can
inspect preparation overlap, prefill and decode, waits and available
hardware samples. In 2.4.1 the run, workers and **System** start expanded.
The phone keeps your selection and zoom when you rotate the screen.
The compact timeline and saved trace provide ways to
inspect the recording on constrained devices. The trace contains timing,
identifiers, authored names and sampled readings. Model text and tool
payloads use separate recording choices. [Read the timing and coverage](PERFETTO.md)

The public Camp editor remains account-free and supports browser-local
editing, review, bundle creation and viewing of selected trace files.
The optional personal **Send to phone** feature retrieves a reviewed
revision from your own HTTPS installation. Installed copies and history
remain usable when it is disconnected. [Pair a personal workspace](PERSONAL-PAIRING.md)

Single-flow owners can leave remote tools disabled in 2.4. Local steps can run. At a step that needs a disallowed remote tool, the
run stops with a permission explanation before dispatch. Recording review also gains bounded per-call previews and
private ZIP staging. The app's **About trollm** dialog identifies its
installed version and update code. The website has its own independently
versioned footer. [Single-flow mode](ANDROID-FLOW-SHARING.md#prepare-one-flow-for-an-operator) ·
[Recording review](RECORDED-TOOL-REPLAY.md) · [Version and build identity](VERSIONING.md)

## Available now

- **The Android app** is available as an experimental signed APK for Android
  13 or later. It brings inputs, model downloads and connection setup into the
  flow screen. Saved runs can be reopened, and completed runs lead with a
  selectable report and a copy button. [Download and verify the APK](INSTALL-ANDROID.md)
- **Bundled flows** give users a short first run and authors a working example
  to adapt. [Anatomy of a flow](ANATOMY-OF-A-FLOW.md)
- **The runtime** follows authored steps, checks tool calls and outputs, and
  saves original evidence for later steps. A coder chooses explicitly granted
  tools where the flow calls for model judgment. A reasoner gives advice in
  ordinary text. The runtime uses authored transitions and verified choices.
  [Anatomy of a flow](ANATOMY-OF-A-FLOW.md) · [Flow reliability](FLOW-RELIABILITY.md)
- **The desktop flow review companion** is available as a public Linux/amd64
  container. It opens source files or bundles so people can inspect steps,
  prompts and tool permissions, leave feedback and compare revisions.
  The companion inspects packages. The Android app and Linux desktop preview
  execute flows.
  [Deployment guide](../apps/flow-review/deploy/README.md) · [GitHub Packages](https://github.com/e2llm/trollm/pkgs/container/trollm-flow-review)

The [Linux desktop preview](../apps/desktop/README.md) targets Linux amd64 and arm64
with CPU inference and a local browser interface. It reuses the same runtime,
adds preparation and connection handling, and retains explicit run recovery.
Its build, native-model and live-connection checks are tracked separately.

## Selected GitHub issues

The issues below describe selected areas of work. Follow [GitHub Issues](https://github.com/e2llm/trollm/issues)
for current status, labels and acceptance criteria. [Contributing](../CONTRIBUTING.md)
covers the issue and pull request process.

| Issue | What remains |
| --- | --- |
| [#1 Show file and field paths in example-validation errors](https://github.com/e2llm/trollm/issues/1) | Add actionable diagnostics and malformed-input tests for the current format, including invalid registry versions under `python3 -O`. Good first issue. |
| [#2 Validate final-report selection and copying on Android](https://github.com/e2llm/trollm/issues/2) | Check selection, partial and full copying, scrolling and reopening a completed report from history on a device or emulator with a stub build. The report already supports selection and has a dedicated full-copy action. |
| [#3 Validate run-control layout at narrow widths and large text](https://github.com/e2llm/trollm/issues/3) | The issue describes the earlier wrapping row. Check Pause and Resume in the run screen and Cancel in the **Run actions** menu at the requested widths, font sizes and run states. A stub build is enough for these layout checks. |
| [#4 Add a deterministic packer for existing v1 flow bundles](https://github.com/e2llm/trollm/issues/4) | The [packing command](FLOW-AUTHORING.md#package-an-existing-v1-flow) accepts existing v1 sources. Test your own packages with the intended models and tools. |
| [#5 Add a small non-browser selection replay walkthrough](https://github.com/e2llm/trollm/issues/5) | The replay helper and tests are available. Add synthetic fixtures and a walkthrough for supported, unsupported and ambiguous selections using that helper. Good first issue. |
| [#6 Collect third-party license and NOTICE material for APK delivery](https://github.com/e2llm/trollm/issues/6) | The issue predates the generated notices and manifest in the 1.1.0 APK. Review what remains against that build and the [notice collector documentation](../THIRD_PARTY_NOTICES.md#notices-accompanying-an-apk) with the maintainer before duplicating the inventory. |

## What remains to validate

On an arm64 Android phone, the signed 2.0.0 app completed **Summarize text**
with a local model. The owner opened the result from History, inspected and
reran its saved prompt, and resumed an interrupted run. The release notes
also identify the exact APK, desktop and viewer builds tested.
[v2.0.0 release checks](https://github.com/e2llm/trollm/releases/tag/v2.0.0)

An in-place 2.4.1 to 2.5.0 APK upgrade, Perfetto, language selection
and a full Summary-30 campaign were exercised on a physical phone.
Verify saved data and recovery separately on your target device,
especially after an interrupted benchmark or a change of store.

Exercise the complete editing journey twice with a real model. Check that
both prior answers retain their original revision. Open an actual stopped trace
offline on a supported handset and a memory-constrained device, including
rotation, cancellation, renderer loss, stream transfer and the compact
timeline or file fallback. Check measured interval and sample coverage
against the saved recording.

Check a signed upgrade with existing drafts, bundles, models and History,
owner-mode remote denial through a local branch and required remote step,
process-loss and observation recovery, and a personal installation with
expired or revoked pairing and interrupted publication transfer. Keep
scripted execution, browser or emulator checks, real local inference and
live connected-service evidence distinct in reports. Follow the relevant
[Android guide](../apps/android/README.md), [editor guide](FLOW-EDITOR.md)
and [pairing guide](PERSONAL-PAIRING.md).

TalkBack navigation, narrow screens with large text, behavior in Doze, and
OAuth refresh during a browser flow still need targeted checks on the build
you plan to use. Issues #2 and #3 describe focused UI checks you can run
with a stub build. [Current GitHub issues](https://github.com/e2llm/trollm/issues)

The [two recorded v342 phone runs](../examples/run-342/README.md) document
particular runs on an earlier APK, with their flow and model files. To add a
new observation, include the APK version, flow revision, model identity and
what happened on the device.

## Proposed authoring changes

Today's flows use the current [plan and bundle formats](../flows/README.md).
The [flow contract direction](FLOW-CONTRACT-DIRECTION.md) and the wider
[authoring pack](FLOW-AUTHORING.md) describe proposals. The [source packer](FLOW-AUTHORING.md#package-an-existing-v1-flow)
works with the existing format. Discuss changes
that affect readers or compatibility with the maintainer.
