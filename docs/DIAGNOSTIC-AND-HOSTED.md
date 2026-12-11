# Improve a flow on Linux and on a phone

Pick a result you can judge. If a workshop note says **Saturday at 10 AM,
Studio 2**, a useful summary should keep both details. Save the note and
that expectation before editing the prompt. You can compare answers on a
workstation and take the better revision back to the phone to see how it
feels in use.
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
   revised flow on the same inputs. In 2.1, you can use a consenting run's
   recorded tool responses to try a revised graph without repeating the
   original operations. Start with exact matching and inspect the first
   divergence. [Replay a flow with recorded tools](RECORDED-TOOL-REPLAY.md)

   Compare the answers with the detail you marked in advance. If the flow
   uses tools, also check which arguments it actually sent and which
   results came back.
   [Flow authoring](FLOW-AUTHORING.md) · [Replay and scoring](../integrations/evidence/replay/README.md#compare-flow-revisions-with-fixed-weights)
3. **Try the revision on the phone.** Save the author's installable flow
   bundle (`.tar`) to **Downloads** on the phone. In **Manage flows → Import
   flow file**, select that file. Open the flow and use its download button
   to get any missing models. Wait for **Models verified and saved**.
   A source-built diagnostic variant also offers **Use local GGUF** for a
   matching test file. Tap **Start run** and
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
