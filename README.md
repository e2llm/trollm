# trollm

trollm (pronounced “tro-le-lem”) is a framework for running **small language
model (SLM) workflows on edge devices**. A **flow** is an authored sequence
of model and tool steps. Start on an Android 13+ phone with the signed app,
a bundled flow and the models it offers to download. The phone runs the flow
locally. To author your own, write the steps in YAML and the prompts in
Markdown. The Linux CPU preview runs the same Rust executor.
[Install on Android](docs/INSTALL-ANDROID.md) · [Linux quickstart](apps/desktop/README.md#install-and-start)

## Improve flows with run evidence

The Android app supports an **evidence-based improvement loop**. Capture is
off by default. Choose what to save for a run, then open it from History to
inspect a model request and reply, replay the call locally, or review an
export. On Linux, change a prompt, tool binding or flow step and compare it
on the same cases with the model weights fixed. Try the chosen flow on the
phone to measure latency and memory.
[Capture, replay and compare](docs/DIAGNOSTIC-AND-HOSTED.md)

Use the local comparison tools on one workstation, or connect the loop to
standard evaluation tools. **MLflow Tracking** records selected measurements.
**Inspect AI** scores labeled responses, locally or through EvalHub on Open
Data Hub. Reviewed examples with reuse consent can be exported as JSONL for
downstream work. [MLflow integration](integrations/evidence/delivery/README.md) · [Inspect AI and EvalHub](integrations/evidence/evalhub/README.md) · [Dataset export](integrations/training/README.md)

## Run a flow on Android

<p align="center">
  <a href="docs/screenshots/android/01-flow-library.png"><img src="docs/screenshots/android/01-flow-library.png" alt="Flow library" width="18%"></a>
  <a href="docs/screenshots/android/02-prepare-flow.png"><img src="docs/screenshots/android/02-prepare-flow.png" alt="Preparing a text summary" width="18%"></a>
  <a href="docs/screenshots/android/03-run-progress.png"><img src="docs/screenshots/android/03-run-progress.png" alt="Local run in progress" width="18%"></a>
  <a href="docs/screenshots/android/04-completed-report.png"><img src="docs/screenshots/android/04-completed-report.png" alt="Completed summary report" width="18%"></a>
  <a href="docs/screenshots/android/05-model-preparation.png"><img src="docs/screenshots/android/05-model-preparation.png" alt="Downloaded model ready for a run" width="18%"></a>
</p>

These screenshots show a text-summary run in an earlier Android interface.

1. **Install the app.** On Android 13 or later, download `app-release.apk` from
   an Android release, open it, and follow Android's prompts.
   [Latest release](https://github.com/e2llm/trollm/releases/latest) · [Installation and verification](docs/INSTALL-ANDROID.md)
2. **Choose or add a flow.** Start with **Summarize text** or **Check a total**
   in the library. Both run locally after their models are downloaded. To add
   a flow, save its `.tar` file on your phone, then tap **Manage flows → Import
   flow file** and select it. [Download the Amazon v342 bundle (.tar)](https://raw.githubusercontent.com/e2llm/trollm/main/examples/run-342/amazon-cart-v342.tar)
3. **Connect a browser if the flow uses E2LLM.** Open the flow's connection setup
   in trollm and choose **Sign in with browser**. In the browser you want the flow
   to use, install the E2LLM extension and connect it with the **same E2LLM account**.
   That browser can be on another computer. [E2LLM browser extension setup](https://e2llm.com/start/)
4. **Run it.** Enter the flow's input and download the required models shown on
   its setup screen. Once they're ready, tap **Start run**, follow progress, and
   read the report when the run finishes.

For the Amazon example, use the connected browser's name or ID, keep only the
intended Amazon tab open in that browser, and follow the example's input format.
The flow updates the cart and stops before checkout. The recorded runs used an
earlier APK and specific model files. [Amazon v342 instructions and run evidence](examples/run-342/README.md)

## Run a flow on Linux (preview)

![Preparing a browser flow in the desktop app with simulated models](docs/screenshots/linux-desktop-setup.png)

The Linux x86-64 preview runs flows with local CPU models. Start the container,
open the app in your browser and choose a flow. You can return to its report
from **History**. [Install and run the Linux preview](apps/desktop/README.md#install-and-start)

You can also run the CPU desktop and flow reviewer together or separately in a
Kubernetes or OKD project. [Install the optional Helm chart](deploy/helm/trollm/README.md)

## Inspect a flow on a desktop

![The Check a total graph and its selected calculator task in the flow viewer](docs/screenshots/flow-review.png)

Pull the public Linux/amd64 viewer image with Docker.

```sh
docker pull --platform linux/amd64 ghcr.io/e2llm/trollm-flow-review:latest
```

Start the container using the flags in the deployment guide.
[Run the viewer with Docker](apps/flow-review/deploy/README.md#start-the-viewer-with-docker)

Open `http://127.0.0.1:8080` on the host running the viewer. Choose **Open files /
tar** to load the same flow bundle, or **Open folder** to load flow source.
The viewer displays the flow's steps, prompts, and tool permissions. The Android
app and Linux desktop preview execute flows and run local models.

## Learn, author and contribute

1. [Learn trollm](docs/LEARN-TROLLM.md) gives a complete product and system picture.
2. [Anatomy of a flow](docs/ANATOMY-OF-A-FLOW.md) follows a smaller, tool-free source
   example through its plan, registry, prompt and existing scripted test.
3. [Authoring a flow](docs/FLOW-AUTHORING.md) starts from intent and task contracts,
   then connects source construction, model evaluation and human review. Its wider
   proposed authoring pack is identified separately from today's method.

The [documentation tracks](docs/README.md) give ordered prerequisites, cumulative
reading costs and stopping outcomes. Use the reference map there for specific
runtime, Android, reliability or security work. Before contributing, read
[AGENTS.md](AGENTS.md) and [Contributing](CONTRIBUTING.md) for the affected layer.

## Current evidence and limits

The bundled examples show how the framework works. For a run you care about,
review the answer against an independent expectation, inspect which steps and
tools executed, and measure how the device handled the workload. The diagnostic
tools report these separately. [Offline comparison](integrations/evidence/README.md) · [Example run archive](examples/run-342/README.md)

For the checks performed on a particular Android build, see its release notes.
[GitHub Releases](https://github.com/e2llm/trollm/releases)

## Repository and contribution boundaries

`crates/` contains the executor, model interface, MCP gateway and UniFFI bridge.
`apps/android/` contains the app. `flows/` and `schemas/` contain current source
references; scripted examples are development fixtures, and procurement is an
incomplete design sketch. The separate [flow review companion](apps/flow-review/README.md)
inspects packages and collects feedback; it does not execute flows.

Trollm remains usable with direct authors and other producers. The optional
[Moray source connector](docs/MORAY-SOURCE-CONNECTOR.md) does not make a Moray
account or central controller a prerequisite for unrelated flows. Each native
contract and its current acceptance scope still applies.

For issues and pull requests, see [Contributing](CONTRIBUTING.md). See [Versioning](docs/VERSIONING.md),
[Security](SECURITY.md) and [Third-party notices](THIRD_PARTY_NOTICES.md) for their
respective release and reporting boundaries.
