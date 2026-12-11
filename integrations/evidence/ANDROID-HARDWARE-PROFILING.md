# Profile a local model on Android

The ordinary Android v2 app can record handset measurements when the owner
opts in for a flow run or a local model-call replay. The separate Diagnostics
RC also offers a small, independent hardware workload with a verified model.
Both use the same native model adapters.

## Observe a flow

Before **Start run** or a cold **Resume saved run**, open **Save extra
run details** and select **Measurements only**. After the worker stops,
open its row from **Run history** and expand **Device measurements**. To
keep a local file, open **Saved run data → Export run data…**, preview
**Measurements only**, then choose **Save file**.

| Observation | Scope |
| --- | --- |
| App CPU time | Process-wide cumulative CPU milliseconds. The delta spans the first and last valid polls from one worker in one process. Other app threads can contribute, and the sum can exceed elapsed wall time. |
| Memory | PSS samples cover the app process. `VmHWM` gives the process lifetime peak RSS. Android's available and total RAM, lowest observed available RAM and low-memory signal cover the whole system. |
| Thermal | Android thermal status has first, highest and last observations. Where available, thermal headroom estimates how much of the device's thermal envelope is in use. A value of 1 corresponds to the severe throttling threshold. The app queries headroom at most once every ten seconds. |
| Battery | Charging and plugged state have their own observation windows. Battery temperature (tenths of a °C), voltage (mV) and net current (µA) are optional timestamped readings. Negative current means discharge. Remaining charge (µAh) and remaining energy (nWh) also describe the whole battery. |
| Inventory | The OS reports the device, SoC and ABIs. Recognized ARM CPU features describe the executing process. Advertised GLES/Vulkan versions and compiled runtime names describe available capabilities. Use the model receipts for the engine or backend actually reported during inference. |
| Model calls | The checkpoint records the selected GGUF digest, context and sampling settings, outcome, input and output token counts and measured verification, loading, preparation, prefill, generation and first sampled token boundaries where the adapter supplies them. Generation includes sampling. |

The foreground observer polls at a nominal one-second interval. The summary
checkpoint retains up to 300 samples per worker. Each quantity has its own observation offsets.
An early or interrupted worker can have partial coverage or no sample at
all. Unsupported readings are omitted. Keep worker intervals separate after
Resume. The runtime reports a configured thread count independently of the
CPU time it observed. Android's general graphics capabilities offer no
evidence about where a particular inference ran.

The poll time is when the app read a value. Android can repeat the last reported
battery temperature or voltage across several polls. Battery temperature comes
from the battery pack. The SoC die has a different sensor. A power rail shared by
multiple components also needs its hardware scope recorded. Keep the raw units
and missing readings when comparing devices.
[Android battery readings](https://developer.android.com/reference/android/os/BatteryManager) · [Android thermal headroom](https://developer.android.com/games/optimize/adpf/thermal)

The offline inspector produces a numeric report from an existing checkpoint.
It records model outcomes and per-phase sample counts, minimum, P50, P90 and
maximum. It also accepts older checkpoints with just PSS and thermal samples.
The JSON report contains neither prompts nor model replies.

```sh
python3 integrations/evidence/hardware_profile.py saved-worker.json --output hardware-report.json
```

[Checkpoint schema](../../schemas/android-diagnostic.v1.schema.json) · [Worker hardware profile schema](../../schemas/android-hardware-profile.v1.schema.json) · [Android process CPU time](https://developer.android.com/reference/android/os/Process#getElapsedCpuTime()) · [System memory](https://developer.android.com/reference/android/app/ActivityManager.MemoryInfo) · [Battery counter units](https://developer.android.com/reference/android/os/BatteryManager)

## Correlate a model step with hardware readings

With **Measurements only** or **Measurements and text** enabled, a flow worker
also records a hardware timeline. After the worker stops, open the run
diagnostics and choose **Save hardware timeline…**. A cold resume has its own
worker file. The timeline contains authored step IDs, model digests, timings,
token counts and hardware observations. The text capture and the normal run
journal stay in their existing files. Older runs can still open and may have
only their original checkpoint.

Convert the saved file on a workstation. Open the resulting `timeline.pftrace`
in Perfetto and select a model slice to inspect the invocation, its verified
weights, its token counts and the number of readings in that slice. The
device readings appear on counter tracks. The two CSV tables use the same boot
timestamps. `capture.json` lists retained poll counts, long poll gaps, dropped
records if known and incomplete intervals.
[Perfetto track events](https://perfetto.dev/docs/instrumentation/track-events)

```sh
python3 integrations/evidence/hardware_timeline.py worker.jsonl hardware-export
```

For a baseline and recovery comparison, take the selected slice's
`intervalId` from `intervals.csv` and pass it to a second export. This adds a
`selection.json` with the observations and coverage for each window. It
identifies complete intervals that overlapped the model call. Readings can
fall within multiple intervals while appearing once in `observations.csv`
and on their corresponding counter track.

```sh
python3 integrations/evidence/hardware_timeline.py worker.jsonl model-selection   --model-interval 6 --window-seconds 30
```

Join the tables on `runId` and `workerId` with
`startNs <= timestampNs < endNs`. Keep workers from a cold resume, a new
process or a reboot separate. Rust reads `CLOCK_BOOTTIME` and Android's
`SystemClock.elapsedRealtimeNanos()` uses the same clock, including suspend.
UTC adjustments do not move the slices. `resolutionNs` is the native clock
resolution. Each Android reading records the boot times immediately before
and after the API call. The sources used here expose no separate sensor
timestamp, so `sensorTimestampNs` is empty. A repeated sticky battery value
means Android returned that value again at the observed poll time.
[Android clock API](https://developer.android.com/reference/android/os/SystemClock) · [Android 13 clock implementation](https://android.googlesource.com/platform/system/core/+/refs/heads/android13-gsi/libutils/SystemClock.cpp)

The timeline retains up to 3,600 polls, 8,192 boundaries and 6 MiB per worker,
and up to eight workers per run. A queue or storage limit can leave gaps.
A hard kill preserves available rows and leaves the capture end and final
drop counts unknown. A tool can complete between polls. A missing interval
endpoint prevents an in-interval join. The capture window follows the active
worker, so baseline and recovery windows report only observations that the
worker actually captured. The separate diagnostic checkpoint still retains
up to 300 summary samples.

Model slices cover the slot call, which can include preparation wait and
executor holds. Verification and loading have tracks per slot, with their
existing native trace IDs when system tracing supplied them. Gateway slices
span the call as observed at dispatch and can include external waiting. A
selected call's earlier setup and durable intent work are visible in its
enclosing node. Native prefill and decode and any kernel temperature sources
remain available through a separate local system capture when the device
supports them. Battery temperature, Android thermal status and kernel
thermal zones have different units and scopes. Keep the system trace private.
[Native phase trace and optional device counters](ANDROID-PERFETTO.md)

To qualify the 2B case, use the pinned Qwen3.5-2B Q3_K_M and the Qwen3.5-0.8B
Q4_K_M baseline from the Amazon run record on one authorized handset. Run the
same tool-free text step with fixed prompt, context, thinking, sampling and
output ceiling. Record charging, cooling, starting temperature, the candidate
APK, actual output tokens and overlap. Repeat in reverse order and compare
the same workload with measurements disabled to estimate capture overhead.
Keep any pre- and post-call readings the selected capture includes because
temperature can rise after the call ends. One run describes the workload and
conditions that were observed on that phone.
[Model pins](../../examples/run-342/models.json)

## Check a verified model

Open the flow's **Setup details**. Under the verified model you want to test,
choose **Check this model**. Review the GGUF identity, file size, engine,
context and sampling settings, then choose **Start model check**. A missing
model can be obtained through the normal verified download or local file picker
in setup. Starting the check uses a separate run and receipt-only capture.
Its prompts are fixed synthetic inputs, and it has no tools or connections.
The original flow retains its own settings, routing and recovery state.

The check makes one first-use call and then alternates two known-answer
questions three times each. Each call has a ceiling of 32 output tokens and
a generation limit of 35 seconds within a five-minute graph budget. Native
preparation or cleanup can take longer. Cancellation, run history and
explicit recovery use the normal Android foreground workflow.

Results distinguish exact stopped answers, different answers, length exits,
timeouts, errors, missing trials and unverified evidence. First use is scoped
to that worker. The OS page cache may already contain the weights. A later
call enters a retained-model timing group only when the receipts support
reuse. Per-case minimum, median and maximum include their measured sample
counts. Time to the first sampled token starts at the native generation
boundary. Model loading and foreground preparation wait have separate scopes.
Use **Saved run data → Export run data…**, preview the measurements, then choose **Save file** to export the check.

For a comparison, run the same workload on the same handset with each
candidate. Repeat in reverse order and retain the exact model, engine,
context and sampling settings. Compare known-answer outcomes before
interpreting speed, and compare output token counts alongside duration.
Shorter replies can finish sooner on the same hardware. A proposed setting
can then be tried explicitly in flow setup and checked in a representative
flow. A public chipset reference alone cannot select a runtime or predict the
quality of a flow.

Compare two receipt exports on a workstation. Confirm that both came from the
same physical handset. The app omits persistent device identifiers, so the
tool checks the recorded hardware profile and asks the operator to confirm
the handset identity.

```sh
python3 integrations/evidence/compare_model_checks.py first.json second.json --same-physical-device --output comparison.json
```

The report shows exact answers for each question, output tokens and retained
inference times. It suggests a configuration for a representative retest when
both scored every trial exactly, the runtime reports comparable execution settings,
thermal and power samples cover both runs without an observed change, and one
configuration has a lower median on both questions. It records **no preference**
when the runs provide insufficient evidence or favor different configurations.

## Compare the same task on two devices

Use one [Android evaluation handoff](README.md#compare-measured-performance-on-the-same-cases)
for both devices. This handoff contains the installable flow, its labelled cases
and the exact model identity. Install the same diagnostic APK, bundle and GGUF
on both devices. A case can replay a model request selected from a previous
run. The case runner executes that request locally. A whole-flow test can also
measure tool or network delays and needs its own end-to-end timing.

1. Record the boards, firmware, cooling, screen state, power policy and charging
   conditions. Start at comparable temperatures and use the same capture
   settings. Record first use and repeated use separately. Restarting the app
   can leave weights in the OS page cache.
2. Run each case on both devices. Keep the answer check, generated token count,
   failures and per-case timings. Repeat the paired runs to see the spread.
   For a sustained test, repeat the workload for long enough to observe whether
   throughput and temperature level off. Keep the early and late samples in order.
3. Save each run's worker checkpoint. Add its verified archive manifest when
   available so the comparison can check the archive budget. Use a new private
   output path. Repeat both run arguments to add more pairs in the same order.

```sh
python3 integrations/evidence/compare_fitness.py android --vary device --platform physical \
  --baseline-handoff handoff --candidate-handoff handoff \
  --baseline-run board-a/checkpoint.json --candidate-run board-b/checkpoint.json \
  --output devices.json
```

`devices.json` identifies both reported hardware profiles and pins their
firmware. `perCase` retains the individual attempts. For each timing metric,
`bothExactSameTokens` compares pairs with matched recorded settings, two
normally stopped reference answers and equal, positive input and output token
counts. Read the pair count alongside the percentage. Missing, repeated and
unsuccessful attempts remain visible in the report. An incomplete worker
receipt window retains its observed calls and is excluded from paired timing.
A worker that failed before configuring the model records zero calls and an
unconfirmed model slot. A missing backend reading
stays visible in the per-call settings. The comparison describes the tested
devices, including their firmware and cooling. A claim about the silicon
alone needs a controlled board experiment.

For an engineering handoff, include the runnable case pack and expected outputs,
APK and native symbols, model and bundle checksums, effective settings, run order
and test conditions. Keep each device's raw worker JSON and one representative
Perfetto trace. The comparison JSON retains matched sample counts, timing and
quality outcomes. Include the number of repeats and their spread so the receiving
team can rerun both the workload and the analysis. Compare a pass with tracing
off to measure collection overhead.

| Investigation | Measurements to look for |
| --- | --- |
| A slow first token | Weight verification, loading, prompt processing and first sampled token in the receipts. CPU scheduling, frequency and page faults help distinguish CPU work from waiting. |
| Throughput falling over time | Generation tokens and duration for each repeat, sampled thermal status, CPU or GPU frequency limits and any available temperature sensors. Battery temperature and chip temperature have different sources. |
| Pressure on memory or the GPU | Process PSS and RSS, reclaim and major faults describe capacity pressure. Controller bytes or cache refill and stall counters help investigate bandwidth. The integrated GPU shares system RAM. GPU activity needs attribution to inference because the display also uses the GPU. |
| Energy per completed task | Retain the rail name, unit, coverage and initial/final energy when a rail is exposed. Batteries and shared rails include other activity. Use a matched idle period for a baseline estimate and identify the measurement scope. |

With a diagnostic build that includes native markers, use the Perfetto guide's
`--model-phases` capture and `analyze` command. Open the raw `.pftrace` in
Perfetto or query it with Trace Processor. The matching JSON identifies which
trace slices belong to each model call. An earlier APK can supply phase durations
in its receipts. The analyzer's `--cpu-scheduling` option measures observed CPU
time for the marker thread and known threads in its process. With a power-enabled
capture, `--rail-energy` reports measured rail deltas and their covered intervals.
For a CPU hotspot investigation retain Android simpleperf's
`perf.data` and the build's `*-native-symbols.zip`. Its ELF has function names
and addresses for the packaged library. For chipset counters, the lab can
attach its own profiler to the same workload. Arm Streamline supports Arm CPU
and selected Arm GPU counters. The chip, firmware and permissions determine
which counters a lab can collect.
[Perfetto capture](ANDROID-PERFETTO.md) · [Android memory](https://developer.android.com/topic/performance/memory-management) · [Power rails](https://perfetto.dev/docs/data-sources/battery-counters) · [Android simpleperf](https://android.googlesource.com/platform/system/extras/+/refs/heads/main/simpleperf/doc/README.md) · [Arm Streamline](https://support.arm.com/tools-and-software/streamline-performance-analyzer) · [Snapdragon Profiler support](https://www.qualcomm.com/developer/software/snapdragon-profiler/support)

## Optional lab and platform measurements

Use the [ADB/Perfetto lab guide](ANDROID-PERFETTO.md) on an authorized test
device when scheduler activity, RSS events or supported system power
counters would help explain a run. The trace can contain other process
names. The helper requires explicit whole-device acknowledgement. For an
independently provisioned Qualcomm runtime and model, the [Genie profile
workflow](GENIE-PROFILE.md) records its own query boundary.

An explicit MLflow metrics delivery can include the worker's observed
hardware values and verified model-check counts. The two benchmark questions
have seven planned trial positions. Ordinary EvalHub model evaluation uses a
separately reviewed case pack and service profile. For a traced worker, a
workstation can also deliver selected CPU and device-rail measurements with
their coverage and source fingerprints. [Evidence delivery](delivery/README.md) · [Phase measurements in MLflow](ANDROID-PERFETTO.md#share-selected-phase-measurements-with-mlflow)
