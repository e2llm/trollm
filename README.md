# trollm

Try a small language model on your phone with a task you already know how to
check. **Summarize text** can shorten a note. **Check a total** can pick two
prices out of a sentence, use a calculator and tell you whether they fit your
budget. Both come with the Android app and work offline once their models are
downloaded. [Install on Android](docs/INSTALL-ANDROID.md)

In trollm (pronounced “tro-le-lem”), a **flow** is the recipe behind a task.
It gives the model short instructions, makes specific tools available and
carries results from one step to the next. Tools can run on the phone or
through a remote Model Context Protocol (MCP) service. To make a flow your
own, change its Markdown prompts or YAML steps. The Android app and Linux desktop share an
Apache-2.0 Rust runtime you can also build into your own project.
[Follow a flow from input to answer](docs/LEARN-TROLLM.md) · [License](LICENSE)

## Run a flow on Android

<p align="center">
  <a href="docs/screenshots/android/01-flow-library.png"><img src="docs/screenshots/android/01-flow-library.png" alt="Choose a starter in the flow library" width="18%"></a>
  <a href="docs/screenshots/android/05-model-preparation.png"><img src="docs/screenshots/android/05-model-preparation.png" alt="See the first model download and its required space" width="18%"></a>
  <a href="docs/screenshots/android/02-prepare-flow.png"><img src="docs/screenshots/android/02-prepare-flow.png" alt="Review the passage to summarize" width="18%"></a>
  <a href="docs/screenshots/android/03-run-progress.png"><img src="docs/screenshots/android/03-run-progress.png" alt="Follow the current step" width="18%"></a>
  <a href="docs/screenshots/android/04-completed-report.png"><img src="docs/screenshots/android/04-completed-report.png" alt="Read the completed report" width="18%"></a>
</p>

These screens follow one workshop note through the 2.1 Android interface.
Tap a picture to enlarge it. Choose **Measurements and text**
before starting if you'd also like to inspect the saved prompt afterward.

1. **Open the flow library.** Install the signed APK on Android 13 or newer.
   [Choose your APK](docs/INSTALL-ANDROID.md) · [Public releases](https://github.com/e2llm/trollm/releases)
2. **Try a short passage.** Open **Summarize text**, paste a few sentences or
   tap **Use editable example**. On 2.1, you can also select text in another
   app, tap **Share**, choose trollm and review the draft before it runs.
3. **Download the model once.** The starter shows the download size and how
   much space to leave free. When the model is ready, tap **Start run**.
   [Choose a smaller model](docs/SUPPORTED-MODELS.md)
4. **Read the answer.** Check that it kept the details you care about, then
   copy it or use **Share result** on a flow that offers it. **Run history**
   lets you come back to the same result.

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

## Run a flow on Linux (preview)

![Previewing a browser flow in the Linux desktop app with simulated models](docs/screenshots/linux-desktop-setup.png)

Use the desktop image on a 64-bit x86 or ARM Linux machine to run the same flow with local
CPU models. Start the container, open its local web address and create a
desktop passphrase. The named data volume keeps your models, flows and run
history between sessions. To deploy the desktop and viewer in a Kubernetes or
OKD project, use the optional Helm chart.
[Start the desktop app](apps/desktop/README.md#install-and-start) · [Deploy with Helm](deploy/helm/trollm/README.md)

## Customize a flow in the browser

In 2.3.0, open **Edit → Make a copy** to turn **Summarize text** into
a meeting action list. Change the instructions, select a model and preview
a sample note. Download the bundle, then import and run it on the same
phone or a Linux desktop. You can switch the active revision later. Saved
runs keep their original files. [Try the meeting example](docs/FLOW-EDITOR.md)

![Changing the instructions in a local copy of Summarize text](docs/screenshots/flow-editor.png)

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

Starting with 2.2.0, choose **Measurements only** on Android or **Record a
Perfetto trace** on Linux before starting a flow. Open its history entry
afterward to save a `.pftrace`. Follow a model call from loading to the
first token, compare it with device readings and see where a tool waited
for a reply. In 2.3.0, tap **View timeline** in Android history for a
compact view, or choose **Traces → Open trace file…** in the browser for
the full viewer. [Record and read a Perfetto trace](docs/PERFETTO.md)

If a summary drops the meeting time, look at what the model saw. Choose
**Save extra run details → Measurements and text** before the run. Afterward
you can read the prompt and reply or rerun that exact request on the phone.
To test new wording, edit the flow’s prompt and use the same note again.
For a tool-using flow on 2.1, **Save tool calls and results** also lets you
try a revision on a workstation against the responses your tools already
gave. Exact replay stops at an unfamiliar call. [Inspect a saved request](docs/INSTALL-ANDROID.md#try-a-saved-prompt-again) · [Replay recorded tools](docs/RECORDED-TOOL-REPLAY.md)

Compare the answers against the same examples, then take your preferred version
back to a phone to measure it there. If you use MLflow, Inspect AI or EvalHub,
the optional integrations accept reviewed evidence and labeled examples.
[Compare runs](integrations/evidence/README.md) · [Evaluate cases](integrations/evidence/evalhub/README.md) · [Prepare a dataset](integrations/training/README.md)

## Learn, author and contribute

Start with the calculator to see how a model choice becomes an exact tool
call. For a first edit, change one prompt in the summary starter and build a
bundle you can import. The flow guides also cover adding tools and choosing
what a later step should do with a saved result.
[Learn trollm](docs/LEARN-TROLLM.md) · [Anatomy of a flow](docs/ANATOMY-OF-A-FLOW.md) · [Edit a starter prompt](docs/FLOW-AUTHORING.md#make-one-small-change-to-an-existing-starter)

<a id="current-evidence-and-limits"></a>

## What the example runs show

The two Amazon logs show what happened on those phones, with those model files
and that flow. Use them to inspect a decision or choose something to test on
your own device. For release-specific device checks, open the notes attached
to the APK you installed. [Read the two runs](examples/run-342/README.md) · [Release notes](https://github.com/e2llm/trollm/releases)

<a id="repository-and-contribution-boundaries"></a>

## Build on trollm

The Android app lives in `apps/android/`, the shared runtime in `crates/`, flow
source in `flows/` and file formats in `schemas/`. Start with the bundled
starters for runnable examples. The optional Moray connector can supply a flow
to the same runtime. [Find a guide](docs/README.md) · [Moray connector](docs/MORAY-SOURCE-CONNECTOR.md)

For issues and code changes, follow the contribution guide. Security reports
have a private channel. [Contributing](CONTRIBUTING.md) · [Working in this repository](AGENTS.md) · [Security](SECURITY.md) · [Versioning](docs/VERSIONING.md) · [Third-party notices](THIRD_PARTY_NOTICES.md)
