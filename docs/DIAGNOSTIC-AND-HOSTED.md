# Improve a flow on Linux and on a phone

Start with a flow you can run locally and one change you want to evaluate.
The v2 Android app lets the device owner choose which parts of
a run to keep. The Linux CPU preview uses the same executor, so an author
can work through a change on a workstation before trying it on the phone.
[Run on Android](INSTALL-ANDROID.md) · [Start the Linux desktop](../apps/desktop/README.md#install-and-start)

## From a run to a flow revision

1. **Capture a run.** Open the flow and expand **Save extra run details**.
   Choose **Measurements only** for timings and device readings or
   **Measurements and text** to keep the actual prompts and replies. The
   default is **Off**. Tap **Start run**. If you saved text, open **Saved
   run data → View prompts and replies** when the run finishes. Select a
   prompt and choose **Run this prompt again…** to review it before
   generating another answer. **Export
   run data…** lets you preview a file before saving or sharing it. Longer
   runs can retain their archived parts together as a ZIP.
   [Android capture and export](../apps/android/README.md#run-evidence-on-android)
2. **Compare one change on Linux.** Inspect the original request and tool
   results. For a prompt edit, rerun that model call with the same upstream
   evidence and model settings. For a binding or graph edit, start the
   revised flow on the same inputs. Use an independent label or observable
   result to assess the answer. Check the recorded steps and tool calls to
   see what the executor actually did.
   [Flow authoring](FLOW-AUTHORING.md) · [Replay and scoring](../integrations/evidence/replay/README.md#compare-flow-revisions-with-fixed-weights)
3. **Try the revision on the phone.** Save the author's installable flow
   bundle (`.tar`) to **Downloads** on the phone. In **Manage flows → Import
   flow file**, select that file. Open the flow and use its download button
   to get any missing models. Wait for **Models verified and saved**.
   If the author supplied a `.gguf` file for private testing, **trollm
   Diagnostics RC** also offers **Use local GGUF** in setup. Tap **Start run** and
   review the result, elapsed time and observed memory use. To check
   recovery, interrupt a disposable read-only run and explicitly resume it
   from History. [Candidate handoff](../integrations/evidence/README.md) · [Android run history and recovery](../apps/android/README.md#run-history-and-recovery)

## Use the tools you need

**Track experiments in MLflow.** From the workstation, export selected run or
device measurements to an MLflow experiment. Alternatively, send a reviewed
archive to the receiver and choose which metrics or artifacts to deliver.
The receiver returns the digest of the bytes it retained.
[Receive and deliver evidence](../integrations/evidence/delivery/README.md)

**Evaluate labeled cases with Inspect AI.** The recorded-results task can
grade saved responses locally. On Open Data Hub, EvalHub can run the Inspect
task on an approved case set. Review what will be sent before enabling the
destination. [Inspect and EvalHub](../integrations/evidence/evalhub/README.md#grade-recorded-results-offline)

**Prepare a reviewed dataset.** Select runs with consent for the intended
reuse, add independent labels or corrections, and keep whole runs and related
scenarios together when splitting the data. The author can hand off the
resulting JSONL files to other tools. [Dataset preparation](../integrations/training/README.md)

**Use a hosted model or a remote tool.** Install the desktop and viewer with
Helm when you need a shared environment. Assign a model endpoint and serving
revision to a slot in the exact flow installation. For a remote MCP tool,
review its definition, arguments and permissions before granting it to the
flow. The executor still controls calls and transitions. Credentials belong
in the deployment. [Helm deployment](../deploy/helm/trollm/README.md) · [MCP contract exchange](../integrations/mcp/README.md)

**Investigate device performance.** A local model check separates first-use
and repeat-call timing, process memory and whole-device conditions. An
optional Perfetto trace can relate model phases to CPU scheduling and the
counters the device exposes. Keep the matching native symbols with the trace.
The optional Qualcomm profiling path requires a compatible SoC, compiled
model, runner and QAIRT runtime.
[Hardware profiling](../integrations/evidence/ANDROID-HARDWARE-PROFILING.md) · [Perfetto](../integrations/evidence/ANDROID-PERFETTO.md) · [Qualcomm profiling](../integrations/evidence/GENIE-PROFILE.md)
