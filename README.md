# trollm

Run a workflow on your phone. A step can use a local model you download,
call a tool such as the calculator, or connect to a service you choose.

[Get trollm for Android or Linux](https://trollm.im/downloads/) ·
[Read the manuals](https://trollm.im/docs/) ·
[Edit a flow in Camp](https://camp.trollm.im/editor/#edit) ·
[Explore phone measurements on Bench](https://bench.trollm.im/)

**Android 13 or later** · [Get it on Google Play](https://play.google.com/store/apps/details?id=com.trollm.app)
· [Xiaomi GetApps](https://global.app.mi.com/details?la=en_US&id=com.trollm.app)
or [download the latest signed APK](https://github.com/e2llm/trollm/releases/latest/download/app-release.apk).
Already have trollm? Keep it installed to preserve your flows, models and
run history. From 2.4.1 or earlier, [follow the upgrade steps](docs/INSTALL-ANDROID.md#choose-your-apk)
before switching to a store.

**In the 2.6.0 source** · [Try a text file](docs/ANDROID-FLOW-SHARING.md#use-a-note-as-text),
[pack a flow](docs/FLOW-AUTHORING.md#package-an-existing-v1-flow),
[check connected tools](integrations/mcp/README.md#check-connected-tools)
or [replay a revision](apps/desktop/README.md#save-tool-calls-for-replay).
You can [try a ticket example](flows/examples/selection-tickets/README.md)
and [test a pair of decisions](integrations/evidence/cases/README.md)
without a browser service or model download. Check the version on your
chosen [release](https://github.com/e2llm/trollm/releases/latest) before following these steps.

[Linux Desktop](apps/desktop/README.md) and
[Flow Editor](docs/FLOW-EDITOR.md#choose-a-language) now offer the same
[29 languages as Android](docs/INSTALL-ANDROID.md#choose-a-language).
On your phone, you can [compare a benchmark or offer it to Bench](docs/SUMMARY-BENCHMARK-ANDROID.md#contribute-to-bench).
You can keep the run on your phone or send a private copy to Camp.
Review exactly what would become public before you approve it.

**Try a [Camp Story](https://camp.trollm.im/stories/).** In
[Who stole Friday?](https://camp.trollm.im/stories/who-stole-friday/v1/),
move a deadline from one task to another. Can you spot the wrong answer?
Try it in a browser without a model or login. Download the activity to
play offline or take the flow to your phone.

Try a small language model on your phone with a task you already know how to
check. **Summarize text** can shorten a note. **Check a total** can pick two
prices out of a sentence, use a calculator and tell you whether they fit your
budget. Both come with the Android app and work offline once their models are
downloaded. [Install on Android](docs/INSTALL-ANDROID.md)

In trollm (pronounced “tro-le-lem”), a **flow** is the recipe behind a task.
It gives the model short instructions, makes specific tools available and
carries results from one step to the next. Tools can run on the phone or
through a remote Model Context Protocol (MCP) service. The Android app includes
a local editor and the full Perfetto viewer. You can make a copy of
a text flow, run it and examine a recording on the same phone. More advanced
flows use Markdown prompts and YAML steps. The Android app and Linux desktop
share an Apache-2.0 Rust runtime you can also build into your own project.
[Follow a flow from input to answer](docs/LEARN-TROLLM.md) · [License](LICENSE)

## Run a flow on Android

<p align="center">
  <a href="fastlane/metadata/android/en-US/images/phoneScreenshots/01-flow-library.png"><img src="fastlane/metadata/android/en-US/images/phoneScreenshots/01-flow-library.png" alt="Choose a starter in the flow library" width="18%"></a>
  <a href="fastlane/metadata/android/en-US/images/phoneScreenshots/02-summary-setup.png"><img src="fastlane/metadata/android/en-US/images/phoneScreenshots/02-summary-setup.png" alt="Review a library notice before starting" width="18%"></a>
  <a href="fastlane/metadata/android/en-US/images/phoneScreenshots/03-local-result.png"><img src="fastlane/metadata/android/en-US/images/phoneScreenshots/03-local-result.png" alt="Read the saved summary" width="18%"></a>
  <a href="fastlane/metadata/android/en-US/images/phoneScreenshots/04-run-timeline.png"><img src="fastlane/metadata/android/en-US/images/phoneScreenshots/04-run-timeline.png" alt="Inspect how long the steps took" width="18%"></a>
  <a href="fastlane/metadata/android/en-US/images/phoneScreenshots/05-perfetto.png"><img src="fastlane/metadata/android/en-US/images/phoneScreenshots/05-perfetto.png" alt="Explore the recording in Perfetto" width="18%"></a>
</p>

These screens show trollm 2.5.0 on Android 16. Tap a picture to enlarge it.
Choose **Measurements only** for timing or **Measurements and text** to
inspect the saved prompt as well.

1. **Open the flow library.** After [installing trollm](docs/INSTALL-ANDROID.md),
   open the app to see the starter flows.
2. **Try a short passage.** Open **Summarize text**, paste a few sentences or
   tap **Use editable example**. You can also select text in another
   app, tap **Share**, choose trollm and review the draft before it runs.
3. **Download the model once.** The starter shows the download size and how
   much space to leave free. When the model is ready, tap **Start run**.
   [Choose a smaller model](docs/SUPPORTED-MODELS.md)
4. **Read the answer.** Check that it kept the details you care about, then
   copy it or use **Share result** on a flow that offers it. **Run history**
   lets you come back to the same result.

Open **Settings → About trollm** in 2.5.2 or later, or **Manage flows → About trollm**
in 2.5.0 to see the installed version, Android update code, build type
and source revision. The website has its own release
version in the footer. [Version and build identity](docs/VERSIONING.md)

Want a first run without a model download? Import **Inspect shared files**
and share a photo or PDF to it. The phone checks the file and creates an
inventory you can share as JSON. [Get the 2.1 example and try it](docs/ANDROID-FLOW-SHARING.md#try-sharing-a-file)

### Try a browser flow

**Browse and summarize** comes with the app. To try someone else's flow, save
its bundle on your phone, then choose **Manage flows → Import flow file**.
The Amazon example comes with its bundle and the logs from two phone runs.
Its steps change a cart and stop before checkout. Read them before trying it
on your account. [Get the flow bundle](examples/run-342/amazon-cart-v342.tar) · [Read the instructions and both runs](examples/run-342/README.md)

For either browser flow, choose **Sign in with browser** in the flow's
connection setup. Install the E2LLM extension in the browser you want to use
and connect it to the **same account**. That browser can be on another
computer. Back on the phone, enter its name or ID and the flow's inputs, then
tap **Start run**. [Set up the browser extension](https://e2llm.com/start/)

### Prepare a phone for one flow

To lend the phone to someone for one task, use **Manage flows → Single-flow
mode** and confirm the selected flow and permissions. In 2.4, remote tools
default to off. Local steps can finish, and a step that needs a denied remote
tool stops with an explanation before contacting its service. The owner can
approve remote access for a new run. Resume retains the original permission.
[Set up a flow for an operator](docs/ANDROID-FLOW-SHARING.md#prepare-one-flow-for-an-operator)

## Run a flow on Linux (preview)

![Previewing a browser flow in the Linux desktop app with simulated models](docs/screenshots/linux-desktop-setup.png)

Use the desktop image on a 64-bit x86 or ARM Linux machine to run the same flow with local
CPU models. Start the container, open its local web address and create a
desktop passphrase. The named data volume keeps your models, flows and run
history between sessions. To deploy the desktop and viewer in a Kubernetes or
OKD project, use the optional Helm chart.
[Start the desktop app](apps/desktop/README.md#install-and-start) · [Deploy with Helm](deploy/helm/trollm/README.md)

<a id="customize-a-flow-in-the-browser"></a>

## Make a flow on your phone

Turn **Summarize text** into a meeting action list. In Android 2.4,
the embedded editor is ready offline from its first opening.

1. Open **Manage flows → Create from example** and choose **Make a copy**.
2. Name the flow, change its instructions and preview them with a sample note.
   Choose a suitable model from the pinned catalogue.
3. Tap **Try on this phone**, review the candidate's instructions, model and
   permissions, then choose **Install and open setup**. Enter the note and
   tap **Start run** once the model is verified.
4. Open the saved result in **Run history**. Choose **Edit this revision** to
   revise the instructions and try the same note again. Older runs retain
   their original revision. The first copy becomes active. Later installs
   keep that default until you choose **Make active** in the revision list.

The constrained editor supports a single text input, one model task and a
prose result. Flows with tools or branching use source authoring. An absent
model needs its verified download before a run. [Try the meeting example](docs/FLOW-EDITOR.md)

![Changing the instructions in a local copy of Summarize text](docs/screenshots/flow-editor.png)

Camp works without an account. Edit and download bundles for your phone or
desktop. To compare a Summary-30 file with another run or a reference
phone, open [Compare runs](https://camp.trollm.im/measurements/).
The file stays in your browser. Personal publication and pairing
require your own enabled self-hosted HTTPS workspace. **Send to phone**
publishes a revision for a paired phone to review and install. Pairing is
optional and project-scoped, and retrieves bundle revisions while keeping
the phone's models, inputs and history on the phone. Installed flows stay
usable offline when the workspace disconnects. [Open the Camp editor](https://camp.trollm.im/editor/) ·
[Pair a personal workspace](docs/PERSONAL-PAIRING.md)

## Inspect a flow on a desktop

![The Check a total graph and the calculator task selected in Flow Review](docs/screenshots/flow-review.png)

Open a bundle in **Flow Review** to see what each step asks the model, which
tools it can call and where its result goes. Pull and start the viewer on a
Linux/amd64 Docker host with a free local port 8080.

```sh
docker pull --platform linux/amd64 ghcr.io/e2llm/trollm-flow-review:latest
docker run --rm --detach --name trollm-flow-review --platform linux/amd64 \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 1g --cpus 2 --tmpfs /tmp --publish 127.0.0.1:8080:8080 \
  ghcr.io/e2llm/trollm-flow-review:latest
```

Open `http://127.0.0.1:8080`. Choose **Review → Open files / tar** for a downloaded
bundle or **Open folder** for flow source. Run the bundle on the phone or
in the desktop app when you're ready to try it.
[Flow Review setup and controls](apps/flow-review/deploy/README.md#start-the-viewer-with-docker)

## Improve flows with run evidence

Choose **Save extra run details → Measurements only** on Android before
starting a flow, or **Record a Perfetto trace** on Linux. When the worker
stops, open its history entry. Android 2.4 includes the full Perfetto
viewer in the APK. Tap **View in Perfetto** to inspect the recording on
the phone, even on first use offline. In 2.4.1 the run, workers and System
tracks open expanded. Select **Prefill** and turn the phone sideways to
see a wider timeline while keeping your selection, zoom and folded groups.

**View timeline** opens the compact native view introduced in 2.3.0.
**Save Perfetto trace…** keeps the full recording for another viewer,
as in 2.2.0 and later.

For hardware and software engineers, follow model verification and loading,
prefill, decoding and the first sampled token. Inspect where preparation
overlapped a running task, where a tool waited for a reply and how app-wide
CPU time, memory and available thermal or battery readings changed. Check
coverage warnings for missing measurements. For CPU scheduling, chip
temperature, power rails or remote service internals, collect their own
measurements. The recording contains private run data such as authored names,
identifiers, model digests, timing and readings. Model text and tool payloads
use separate capture choices. If the full viewer needs more memory, use the
compact timeline or keep the trace for a larger machine.
[Record and read a Perfetto trace](docs/PERFETTO.md) · [Hardware profiling](integrations/evidence/ANDROID-HARDWARE-PROFILING.md)

If a summary drops the meeting time, look at what the model saw. Choose
**Save extra run details → Measurements and text** before the run. Afterward
you can read the prompt and reply or rerun that exact request on the phone.
To test new wording, edit the flow’s prompt and use the same note again.
For a tool-using flow on 2.1, **Save tool calls and results** also lets you
try a revision on a workstation against the responses your tools already
gave. In 2.4 the owner can reveal retained arguments and results from the
recording before saving its ZIP. Exact replay stops at an unfamiliar call.
[Inspect a saved request](docs/INSTALL-ANDROID.md#try-a-saved-prompt-again) · [Replay recorded tools](docs/RECORDED-TOOL-REPLAY.md)

Compare the answers against the same examples, then take your preferred version
back to a phone to measure it there. If you use MLflow, Inspect AI or EvalHub,
the optional integrations accept reviewed evidence and labeled examples.
[Compare runs](integrations/evidence/README.md) · [Evaluate cases](integrations/evidence/evalhub/README.md) · [Prepare a dataset](integrations/training/README.md)

## Learn, author and contribute

Start with the calculator to see how a model choice becomes an exact tool
call. Try a personal summary copy on Android or make a source edit to a starter
prompt and build a bundle. The flow guides cover adding tools and choosing
what a later step should do with a saved result.
[Learn trollm](docs/LEARN-TROLLM.md) · [Anatomy of a flow](docs/ANATOMY-OF-A-FLOW.md) · [Edit a starter prompt](docs/FLOW-AUTHORING.md#make-one-small-change-to-an-existing-starter)

<a id="current-evidence-and-limits"></a>

## What the example runs show

The two Amazon logs show what happened on those phones, with those model files
and that flow. Use them to inspect a decision or choose something to test on
your own device. For device and upgrade evidence, use the notes attached to the
exact APK you install. [Read the two runs](examples/run-342/README.md) · [Release notes](https://github.com/e2llm/trollm/releases)

<a id="repository-and-contribution-boundaries"></a>

## Build on trollm

The Android app lives in `apps/android/`, the shared runtime in `crates/`, flow
source in `flows/` and file formats in `schemas/`. Start with the bundled
starters for runnable examples. The optional Moray connector can supply a flow
to the same runtime. [Find a guide](docs/README.md) · [Moray connector](docs/MORAY-SOURCE-CONNECTOR.md)

For issues and code changes, follow the contribution guide. Security reports
have a private channel. [Contributing](CONTRIBUTING.md) · [Working in this repository](AGENTS.md) · [Security](SECURITY.md) · [Versioning](docs/VERSIONING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)
