# Find your way around trollm

For a first run, open **Summarize text** and give it a few sentences you
know well. The Android guide takes you from the APK download to a saved
answer. Prefer a keyboard? Start the Linux desktop and try the same starter
in your browser.
[Install or update](INSTALL-ANDROID.md#choose-your-apk) ·
[Read the manuals in your language](https://trollm.im/docs/) ·
[Run on Android](INSTALL-ANDROID.md#first-run) · [Run on Linux](../apps/desktop/README.md#install-and-start)

| If you'd like to… | Start here |
| --- | --- |
| Send a note or web address from another Android app | [Share into a flow](ANDROID-FLOW-SHARING.md) |
| Try Microsoft’s 1.58-bit model offline | [Run BitNet on Android or Linux](BITNET.md) |
| Pick a model for a phone with less memory or storage | [Choose a model](SUPPORTED-MODELS.md) |
| Understand why a particular answer came back | [Follow the calculator example](LEARN-TROLLM.md) or [inspect a saved prompt](INSTALL-ANDROID.md#try-a-saved-prompt-again) |
| See what a downloaded flow can do before running it | [Open it in Flow Review](../apps/flow-review/deploy/README.md#start-the-viewer-with-docker) |
| Customize and try a text flow on a phone or computer | [Copy a starter in Flow Editor](FLOW-EDITOR.md) |
| Send a personal published revision to a phone | [Pair and review a workspace publication](PERSONAL-PAIRING.md) |
| Change one instruction and try it again | [Edit a starter prompt and build a bundle](FLOW-AUTHORING.md#make-one-small-change-to-an-existing-starter) |
| Find out which model phase, tool or wait took time | [View and export a Perfetto trace](PERFETTO.md) |
| Compare two versions of a flow on the same tool results | [Record a run and replay its tools](RECORDED-TOOL-REPLAY.md) |
| Hand someone a phone prepared for a single task | [Set up single-flow mode](ANDROID-FLOW-SHARING.md#prepare-one-flow-for-an-operator) |
| Decide what to keep or share from a run | [Your data on Android](ANDROID-DATA.md) |
| Compare local model performance on a phone | [Run Summary-30 and save measurements](SUMMARY-BENCHMARK-ANDROID.md) |

## Reading tracks

Choose the route that matches what you want to build. The calculator
walkthrough explains the roles. The smaller summary example puts an entire
plan, prompt and test side by side.

| Route | Read in this order | Try it when you finish |
| --- | --- | --- |
| Compare a different model engine | [Choose a model](SUPPORTED-MODELS.md) → [Run the BitNet example](BITNET.md) → [Compare a saved request](DIAGNOSTIC-AND-HOSTED.md) | Run a small, tool-free task with the same input and inspect both answers. |
| Get oriented | [Project overview](../README.md) → [Learn trollm](LEARN-TROLLM.md) | Trace two prices from the input to the final report. |
| Read a flow's source | Get oriented → [Anatomy of a flow](ANATOMY-OF-A-FLOW.md) → its [plan](../flows/examples/minimal-summary.flow.yaml), [registry](../flows/tasks/minimal-summary.tasks.yaml), [prompt](../flows/tasks/prompts/minimal-summary.md) and [test](../crates/trollm-core/tests/direct_authoring.rs) | Find the file to change and the test that exercises the step. |
| Design and evaluate a flow | Get oriented → Anatomy → [Authoring](FLOW-AUTHORING.md) → [Practices](FLOW-PRACTICES.md) → [Prompting](FLOW-PROMPTING.md) → [Flow reference](../flows/README.md) | Choose an expected answer and an ambiguous example for each model task. |
| Route or repeat work | Get oriented → Anatomy → [Adaptive flows](ADAPTIVE-FLOWS.md) → [Reliability](FLOW-RELIABILITY.md) → [Result artifacts](TASK-RESULT-ARTIFACTS.md) → [Child returns](amazon-generalization/G2-CONTRACT.md) | Identify which saved result and exit take the flow to its next step. |
| Work on Android | Get oriented → [Android app guide](../apps/android/README.md) → [Model preparation](MODEL-PREPARATION.md) → [Versioning](VERSIONING.md) | Follow a Start, a process interruption and an explicit Resume. |
| Contribute | Get oriented → [Working in trollm](../AGENTS.md) → [Contributing](../CONTRIBUTING.md) → [Project premise](PREMISE.md) | Find the module, its contract and the smallest check that covers your change. |


## Choose the relevant contract

| When you're working on… | Use… |
| --- | --- |
| Steps, context or generation limits | [Adaptive flows](ADAPTIVE-FLOWS.md) and the linked runnable example. For an ordinary call with known arguments, see [Direct tool execution](DIRECT-TOOL-EXECUTION.md). |
| Tool arguments, arithmetic or filtering records | [Built-in tools](BUILTIN-TOOLS.md) for exact input and output formats. |
| Repeated child calls, item outcomes or saved MCP results | [Flow reliability](FLOW-RELIABILITY.md), [Task-specific artifacts](TASK-RESULT-ARTIFACTS.md), [Collection contracts](amazon-generalization/README.md) and [Run measurements](amazon-generalization/PERFORMANCE.md). |
| Model choices, tool grants or what a run actually saved | [Flow prompting](FLOW-PROMPTING.md) and [Inspect run evidence](RUN-EVIDENCE.md). |
| Testing a model change on labeled examples | [Capture and compare](DIAGNOSTIC-AND-HOSTED.md), [Inspect AI and EvalHub](../integrations/evidence/evalhub/README.md), [MLflow](../integrations/evidence/delivery/README.md) and [Reviewed datasets](../integrations/training/README.md). |
| Android input, model downloads, sign-in or worker lifetime | [Android app guide](../apps/android/README.md) and [Model preparation](MODEL-PREPARATION.md). |
| A package from Moray or another source | [Moray source connector](MORAY-SOURCE-CONNECTOR.md) and [Native collection members](NATIVE-COLLECTION-MEMBERS.md). |
| A new runtime capability or an authoring tool | [Project premise](PREMISE.md), [Current architecture](ARCHITECTURE-ANDROID.md), [Proposed contract changes](FLOW-CONTRACT-DIRECTION.md) and [Proposed authoring pack](FLOW-AUTHORING.md#supply-the-authoring-pack). |
| Shipping an APK or reporting a vulnerability | [Versioning](VERSIONING.md), [Third-party notices](../THIRD_PARTY_NOTICES.md), [Security](../SECURITY.md) and [Enterprise security](SECURITY-ENTERPRISE.md). |

## Status and evidence

To decide whether a flow suits a real job, read its answer, check which
tools ran and measure the cost on the device you plan to use. The two Amazon
phone runs make a useful pair to inspect. The product plan and issue tracker
cover current work. [Example logs](../examples/run-342/README.md) ·
[Current evidence and limits](../README.md#current-evidence-and-limits) ·
[Product plan](PRODUCT-PLAN.md)
