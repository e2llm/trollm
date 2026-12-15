# Android lab traces with Perfetto

Use this optional host-side capture when a controlled Android test needs kernel
scheduling or memory context. It runs independently of the app and its evidence
export. Use a dedicated lab device or emulator with synthetic data and one ADB
operator. The capture covers the whole device and can include other processes’
thread names and IDs. The default configuration selects scheduling and RSS
events. App instrumentation and power counters are opt-in. The helper does not
request process command lines, payloads, screens, logs, system calls or stack
samples.

Use Python 3.11+ on Linux or macOS, Android 13+ with a working system Perfetto,
and an already authorized ADB connection. Choose a private local directory and a
new filename. Start the workload manually during the selected capture window.

```sh
python3 integrations/evidence/android_perfetto.py \
  --serial "$LAB_SERIAL" --whole-device --duration 10 --max-mib 8 \
  --output "$PRIVATE_LAB_DIR/run-01.pftrace"
```

Pass `--adb /path/to/adb` if ADB is outside your PATH. Choose 1–30 seconds
and 1–16 MiB. Perfetto records in bounded memory and writes via ADB standard
output, with a separate hard size cap and timeout on the host. The helper uses
the existing ADB connection and needs no root, global settings changes, device
files or upload. It publishes a new mode-0600 file only after checking for
scheduling events. The destination filesystem must support hard links.
[ADB command targeting](https://developer.android.com/tools/adb#directingcommands)
[Perfetto Android capture](https://perfetto.dev/docs/learning-more/android)
[Trace config and buffer policies](https://perfetto.dev/docs/concepts/config)
[Perfetto command reference](https://perfetto.dev/docs/reference/perfetto-cli)


For an app-only timeline, a 2.2.0 Android or Linux build exports the
`.pftrace` directly from run history. Use that view for graph steps, model
phases, tools and waits. The lab command below works with a system trace
and the corresponding diagnostic checkpoint.
[Application traces](../../docs/PERFETTO.md) · [Per-worker CSV files](ANDROID-HARDWARE-PROFILING.md#correlate-a-model-step-with-hardware-readings)

## Interpret the capture

Save the JSON printed by the command with your private notes and workload run ID.
It includes the trace SHA-256 and host UTC timestamps bracketing the ADB capture.
The timestamps include setup and readback time. Use Perfetto’s device timestamps
for timing within the trace. At high event rates the device buffer can fill
before the configured duration ends. A zero value for
`ftraceBundlesReportingLoss` means no retained kernel bundle carried a loss
marker. It does not establish full trace coverage.
[Perfetto clock synchronization](https://perfetto.dev/docs/concepts/clock-sync)
[Kernel event bundle format](https://github.com/google/perfetto/blob/main/protos/perfetto/trace/ftrace/ftrace_event_bundle.proto)

| Report field | What the helper checks | Interpretation |
| --- | --- | --- |
| `schedSwitch` | `linux.ftrace` reported kernel `sched/sched_switch` events | Context switches across CPUs. Use the trace timeline to examine when threads run. |
| `rssStat` | `linux.ftrace` reported RSS events, using throttled events when supported | Event-driven resident-set components in bytes. Process attribution can be incomplete and coverage depends on the kernel and workload. Use the app’s own sampler for PSS. |
| `battery` | With `--power` and an advertised `android.power` source, at least one requested battery field appeared | Depending on the device, packets can include charge in µAh, capacity in percent, or signed current in µA. Charging and overall device activity affect the reading. |
| `powerRails` | With `--power` and an advertised `android.power` source, rail energy samples appeared | Cumulative energy in µW·s for hardware-defined groups, where the device HAL exposes it. Emulator values can be simulated. |
| `hardwarePerformanceCounters` | `unknown` | Instructions, cycles, cache misses and accelerator utilization are outside the collection. |

An absent `android.power` source yields `not_advertised`. A source can
advertise support while producing no battery or rail samples. That yields
`no_samples`. Missing RSS events also produce `no_samples` unless Perfetto
reports that the kernel event was missing or could not be enabled, in which
case the status is `unavailable`. These statuses represent measurement
availability. Power samples cover the device or a hardware rail. The trace
cannot attribute their energy to an individual app, model or run.
[CPU scheduling](https://perfetto.dev/docs/data-sources/cpu-scheduling)
[RSS counters](https://perfetto.dev/docs/data-sources/memory-counters)
[Battery counters and power rails](https://perfetto.dev/docs/data-sources/battery-counters)
[Rail energy units](https://github.com/google/perfetto/blob/main/protos/perfetto/trace/power/power_rails.proto)

## Capture native model phases

Use a diagnostic APK with native phase instrumentation and a workload with a
diagnostic checkpoint export. Start the capture, then start or resume the
workload within the capture window. Use the same private directory for the
trace and the checkpoint from that run. If you need to see verification and
loading, capture before starting the run. Prepared or reused model state can
skip these phases.

```sh
python3 integrations/evidence/android_perfetto.py \
  --serial "$LAB_SERIAL" --whole-device --duration 20 --max-mib 8 \
  --model-phases --output "$PRIVATE_LAB_DIR/model-phases.pftrace"
```

`--model-phases` requests app ATrace for `com.trollm.app.diagnostic.rc` by
default and adds the device context below. To capture an earlier diagnostic
APK, pass `--application-id com.trollm.app.diagnostic` for the alpha or
`--application-id com.trollm.app.diagnostic.trial` for the field trial. The
capture report records the selected package as `atraceApp`. The `ftrace/print`
stream can also carry annotations from a concurrent tracing session. Use a
dedicated lab device and keep the raw trace and analysis private. Power
collection requires `--power`.
[Android app trace events](https://perfetto.dev/docs/data-sources/atrace)

| Additional report field | What the helper checks |
| --- | --- |
| `modelPhaseBegins` | The raw trace contains begin markers with names matching `trollm/<32 lowercase hex characters>/<phase>`. Use offline analysis for completed slices and receipt association. |
| `atraceWarningsPresent` | A retained ftrace statistics packet included an ATrace warning. A warning can be nonfatal. An explicit missing or failed `ftrace/print` event is reported separately as `unavailable` when no model markers appeared. |
| `cpuFrequencyChanges` | `power/cpu_frequency` reported frequency changes in kHz for individual CPUs or CPU clusters. A steady clock or unsupported event can leave this empty. |
| `thermalTemperature` | `thermal/thermal_temperature` reported kernel thermal-zone temperatures. Availability, sensor coverage and cadence depend on the kernel. |
| `availableMemory` | `linux.sys_stats`, when advertised, reported the device-wide `/proc/meminfo` `MemAvailable` estimate. The request polls every 500 ms. |
| `bufferChunksDiscarded` | The sum of explicit cumulative discard counters in the latest service statistics packet. The field is `null` if that packet is absent, lists no session buffers, or omits the counter for any listed buffer. |

Unavailable and empty sources leave their status visible in the summary. CPU
frequency, temperature and memory are device context. The Android checkpoint's
PSS and thermal-status samples have their own measurement definitions.
[CPU frequency](https://perfetto.dev/docs/data-sources/cpu-freq)
[Memory counters](https://perfetto.dev/docs/data-sources/memory-counters)
[Ftrace statistics](https://github.com/google/perfetto/blob/main/protos/perfetto/trace/ftrace/ftrace_stats.proto)
[Trace buffer statistics](https://github.com/google/perfetto/blob/main/protos/perfetto/common/trace_stats.proto)

## Match a trace to model-call receipts offline

Use an installed Perfetto `trace_processor_shell` binary from v55 or later.
The official download wrapper can fetch a binary on first use, so pass the
native executable for offline analysis. The helper
gives Trace Processor a private temporary copy of the bounded trace and removes
it when the query finishes. The JSON report goes to stdout and includes the
SHA-256 values of the input bytes it analyzed.
[Trace Processor CLI](https://perfetto.dev/docs/reference/trace-processor-cli)

```sh
python3 integrations/evidence/android_perfetto.py analyze \
  --trace "$PRIVATE_LAB_DIR/model-phases.pftrace" \
  --checkpoint "$PRIVATE_LAB_DIR/diagnostic.json" \
  --trace-processor /path/to/trace_processor_shell
```

The `modelCalls` list shows each receipt's `seq` and transient IDs. The
`traceCallId` identifies `prepare`, `prefill` and `decode` and can also join
an optional `call` slice. `tracePreparationId` identifies `verify` and `load`,
which may run asynchronously on a different thread. A receipt without a given
ID has `null` for that field. The `phases` list has one row per ID and phase,
with the matching receipt sequences and the candidate slices. A duration is
elapsed time on Perfetto's trace timeline in nanoseconds. Use `sliceId` to find
the exact row in PerfettoSQL.

| Phase status | Meaning |
| --- | --- |
| `matched` | One receipt claims the phase ID and Perfetto found one complete slice. |
| `absent` | The receipt has the ID, but Perfetto found no slice for that phase. |
| `unfinished` | The ID belongs to one receipt, and Perfetto saw the slice begin without a captured end. `durationNs` is `null`. |
| `ambiguous` | Multiple receipts claim the same phase ID, or Perfetto found multiple slices for that ID and phase. The report preserves the candidates without assigning a receipt duration. |
| `unmatched` | A slice name matches the phase format, but no receipt has the ID in the expected field. |

Analysis records the checkpoint or frozen export's `applicationId` and joins
exact IDs and phase names on marker thread tracks. When the trace contains
full process names, only the recorded package's slices are eligible. Slices
with missing or Android-truncated process names rely on the marker correlation
alone. Capture boundaries, skipped phases, receipt omissions, disabled ATrace
and packet loss can all leave gaps. The configured duration is a collection
request, and the host UTC timestamps bracket the ADB operation. Inspect `ftraceBundlesReportingLoss`,
`bufferChunksDiscarded` and `atraceWarningsPresent` before interpreting timings.
Zero loss counters cover only the loss mechanisms they report. Synchronous
ATrace ends use a thread's nesting stack, so dropped markers can affect which
retained begins and ends pair up. Slice duration includes time spent off CPU.
Use the trace for elapsed phase and scheduler context. Attributing activity to
a particular inference backend requires runtime or driver evidence.
[PerfettoSQL `slice` table](https://perfetto.dev/docs/analysis/sql-tables#slice)

## Match a frozen-call session offline

Capture with `--model-phases`, run the frozen-call pack on the diagnostic
APK during the capture, and export that session after it reaches a terminal
state. Use the export from the same session and handset as the local trace.
Add `--power` when capturing if you plan to analyze rail energy.
The redacted export contains the marker IDs. Keep both inputs and the analysis
in the private lab directory.

```sh
umask 077
python3 integrations/evidence/android_perfetto.py analyze \
  --trace "$PRIVATE_LAB_DIR/model-phases.pftrace" \
  --checkpoint "$PRIVATE_LAB_DIR/frozen-call-results.json" \
  --trace-processor /path/to/trace_processor_shell \
  --cpu-scheduling --rail-energy > "$PRIVATE_LAB_DIR/frozen-phase-report.json"
```

The report has scope `frozen_model_calls_and_local_trace`, pins the exact
export as `frozenResultsSha256`, and records the run ID, model and pack digests,
and diagnostic APK provenance from the export. `session.preparation` carries
the single native ID for verification and loading. Each completed case carries
its own case ID, request digest, finish, model state and optional `traceCallId`.
The `owners` field on each phase identifies the session preparation or the
individual case. The shared load belongs to the session even if several cases
used the loaded model.

Coverage includes the planned and completed counts, the next case submitted but
unconfirmed if recorded as `pendingCase`, and the remaining `unreportedCases`
count. An unsupported BitNet grammar case appears with its explicit finish and
a null marker ID. A completed call with a null marker ID, or a pending case whose
receipt never committed, has no native ID available for a join. An unclaimed
marker remains `unmatched`. An interrupted session can still have completed
phases and committed case receipts.

The phase-level `durationNs` is assigned for a unique, complete match with
no detected continuity loss. For `trace_loss_reported` or
`unsupported_trace_format` (compressed packets), it remains null and any raw
candidate slices are retained for inspection. Slice times come from the trace
timeline. Native export timings are measured separately. The scheduling and
rail options work in this local report. The numeric `--metrics-output` envelope
for MLflow requires a workflow checkpoint with journal receipt sequences.

## Measure CPU time and energy during a phase

Capture with `--model-phases` and add `--power` to collect rail samples.
Use one original trace from one device and the checkpoint from
that run. Either analysis option can be used on its own. The following
command writes the measurements to a local JSON file.

```sh
umask 077
python3 integrations/evidence/android_perfetto.py analyze \
  --trace "$PRIVATE_LAB_DIR/model-phases.pftrace" \
  --checkpoint "$PRIVATE_LAB_DIR/diagnostic.json" \
  --trace-processor /path/to/trace_processor_shell \
  --cpu-scheduling --rail-energy > "$PRIVATE_LAB_DIR/phase-report.json"
```

Only uniquely matched, finished phases receive measurements. Open their
`sliceId` in Perfetto to inspect the underlying events. The `durationNs`
field is wall time. The optional sections answer two different questions.

| Measurement | How to read it |
| --- | --- |
| `cpuScheduling.markerThread` | `observedRunningNs` sums the part of each closed scheduler interval that falls inside the phase for the thread that emitted its marker. `overlapSliceCount` counts the contributing intervals. |
| `cpuScheduling.knownProcessThreads` | The same calculation includes all threads the trace attributes to that process, including the marker thread. With concurrent work on several cores, this sum can exceed the phase's wall time. It can include other activity in that process. Missing thread membership limits coverage. |
| `railEnergy.rails` | Each entry names a trace-local `trackId`. `energyDeltaUj` is the change in the device rail's cumulative energy in microjoules, between `firstSampleNs` and `lastSampleNs`. Both readings must be inside the phase, including its boundaries. `coveredNs` gives the actual measurement interval. |

A CPU status of `no_closed_overlap` means there was no usable closed run
interval for that scope. A missing process association, conflicting scheduler
intervals or reported loss can also leave the time `null`. Thread time alone
cannot distinguish waiting for a worker, thermal throttling and memory stalls.
[Perfetto CPU scheduling](https://perfetto.dev/docs/data-sources/cpu-scheduling)

A rail needs at least two distinct sample times and a nondecreasing counter.
A reported zero is a measured zero delta. A single sample time, a counter
decrease, conflicting readings or reported loss leaves the delta `null`.
An empty `rails` list can simply mean the phase finished between samples.
Consult each status and coverage interval before comparing runs. Use the
following PerfettoSQL query to identify the rail in the raw trace.

```sql
SELECT id, name FROM counter_track WHERE type = 'power_rails' ORDER BY id;
```

For example, if a 60 ms phase contains rail readings 50 ms apart, the
reported energy covers those 50 ms. It includes all activity supplied by
that rail. Rails can overlap, as can nested model phases. Keep their values
separate.

The optional measurements use the uncompressed trace packets to check for
loss and to corroborate rail readings. Compressed packets yield
`unsupported_trace_format` for these measurements. A positive loss observation
in an earlier snapshot can still withhold a measurement when the final buffer
counter is empty. A longer uncompressed trace from a lab recorder can be
analyzed within the same file and sample limits. Legacy recordings can omit
the rail session identifier. After a writer reset in such a recording, the
helper requires a single recording header, a verified boot-time clock and a
complete, unchanged descriptor replay by the same writer. The header, clock
and power packets used to verify an epoch must each carry one supported
payload. Rail measurement time ranges must be disjoint across epochs.
A phase can receive a delta
only when its entire interval fits within that epoch's measurement times and
between its first and last power packets on the same boot-time clock. A phase
in a gap or extending beyond a range has status `outside_rail_epoch`. Any in-phase
sample times remain visible, with `energyDeltaUj` and `coveredNs` set to `null`.
Ambiguous replay or overlapping ranges make rail identity unsupported.
Legacy recordings can omit the identifiers that would reveal a splice.
Preserve the original file and the capture conditions alongside its hash.
[Perfetto power data sources](https://perfetto.dev/docs/data-sources/battery-counters) · [Android rail measurement units](https://github.com/google/perfetto/blob/main/protos/perfetto/trace/power/power_rails.proto)

## Share selected phase measurements with MLflow

Run the analysis on the workstation that holds the trace and matching diagnostic checkpoint. Add `--metrics-output` to write a new private JSON file for the receiver. In this example `phase-report.json` is the full local analysis, and `phase-upload.json` contains the numbers selected for delivery.

```sh
umask 077
python3 integrations/evidence/android_perfetto.py analyze \
  --trace "$TRACE" --checkpoint "$CHECKPOINT" --trace-processor "$TRACE_PROCESSOR" \
  --cpu-scheduling --rail-energy --metrics-output phase-upload.json > phase-report.json
```

The default selection covers all phases associated with the checkpoint. To share only generation for model-call event 4, add `--receipt-seq 4 --phase decode`. These two options narrow the metrics file. The full report remains available on stdout. Choose either CPU scheduling, rail energy, or both. The envelope supports up to 128 receipts, 1,024 rail rows and 1 MiB. Split a larger selection by receipt and phase.

Inspect the file before sending it. It contains the selection, counts of matched, absent, ambiguous and unfinished phases, and numbers for complete, uniquely matched phases. A rail with insufficient samples keeps its status and a null energy delta. A measured zero remains zero. SHA-256 fingerprints link the archive to the exact trace and checkpoint bytes and to the canonical JSON of the local analysis. The original files stay on the workstation. [Metrics schema](../../schemas/android-phase-metrics.v1.schema.json)

Set `RECEIVER` to your configured HTTPS receiver and `TROLLM_EVIDENCE_RECEIVER_TOKEN_FILE` to its private token file. Store the reviewed file, then queue its metrics for the configured MLflow experiment. The same commands work with an independent receiver or the optional Helm deployment. [Receiver configuration and TLS](delivery/README.md)

```sh
archive_sha256=$(python3 integrations/evidence/delivery/submit.py \
  --receiver "$RECEIVER" store --phase-metrics-only phase-upload.json)
python3 integrations/evidence/delivery/submit.py \
  --receiver "$RECEIVER" queue "$archive_sha256" mlflow
python3 integrations/evidence/delivery/submit.py \
  --receiver "$RECEIVER" status "$archive_sha256" mlflow
```

MLflow records the measurement source as `operator-supplied-host-perfetto`. Use the checkpoint digest to find the corresponding diagnostic export. CPU metrics distinguish the marker thread from known process threads. Rail keys include the trace digest and track ID because another recording can assign the same ID to a different rail. Each rail's energy covers its measured sample interval and all activity supplied by that rail. The receiver accepts this format for numerical MLflow delivery.
