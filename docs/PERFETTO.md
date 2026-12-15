# Find where a flow spent its time

In a 2.2.0 build you can save a run as a Perfetto trace directly from Android
or the Linux desktop. Open the `.pftrace` file in [Perfetto](https://ui.perfetto.dev/)
with **Open trace file**. You can inspect overlapping work, waits, failures and
device readings without connecting a debugger or recording model text.

## Record a run

| Where | Before starting | When the worker has stopped |
| --- | --- | --- |
| Android flow | Choose **Save extra run details → Measurements only**. **Measurements and text** also saves prompts and replies separately. | Open the run in **Run history**, then choose **Perfetto trace → Save Perfetto trace…** and a local destination. |
| Android prompt rerun | Run a saved prompt or a reviewed prompt pack. The rerun records measurements, with an independent choice about replies. | In **Prompt reruns**, choose **Save Perfetto trace…** beside the finished or interrupted session. |
| Linux desktop | Select **Record a Perfetto trace** on the flow preparation screen. | Open the run from **History** and select **Download Perfetto trace**. |

Flow recording starts off. An author can disable measurements with
`diagnosticCapture: off` in setup. **Save tool calls for replay** is an
independent choice. A paused worker can still be alive. Wait for it to finish
or stop before exporting. A failed run can still explain what went wrong.

An in-process Resume keeps the existing recording choice. Android asks again
when you resume after process loss. On desktop the original choice follows the
saved run. **Delete trace…** removes the local recording and disables further
collection for that run. On Android, deleting saved diagnostic data removes the
associated timelines. Deleting a prompt rerun removes its recording. Any files
you already exported stay where you saved them.

## Read a trace

Try **Check a total** with two prices and a separate budget. Expand the run and
worker tracks. Follow the first `node sum` attempt to its coder call, then
look for `local.calculate`. The next node, `compare`, uses the saved sum
directly. Its `direct_tool_step` marker and tool slice show when that happened.
The reasoner can already be loading while the coder works.

| Question | What to look for |
| --- | --- |
| Where did the time before the first reply go? | Follow startup, model verification and loading, the foreground wait for the prepared slot, prompt assembly, native preparation, prefill and **First sampled token**. |
| Was a model still generating? | **Decode** covers local generation. The outer model slice can include waiting, a user hold and teardown. Look for the finish reason, token counts and verified weight digest. |
| Did the tool reach the network? | Follow the attempt through validation, preparation and gateway dispatch. Inspect local calls, cache observations, page fetches, credential checks and transport intervals. The client observes remote elapsed time. Server and browser internals require measurements there. |
| Why did a step repeat or stop? | Inspect transitions, route names, item index, retry backoff, pauses, cancellation, budget and error markers. The `run_ended` outcome tells you how execution ended. A mutation intent can exist without a returned result. |
| What else was happening? | Compare the time range with snapshot writes, journal appends, parallel model preparation and hardware counters. Intervals overlap. Adding their durations can count the same time twice. |

Select a slice to see its arguments. Use the worker, executor epoch, frame,
attempt, and call ordinal to distinguish repeated work. `spanId` pairs the two
ends of an interval within a worker. `parentId` identifies the originating
operation. Arrows connect nearby related events. The exporter retains a
256-packet window for drawing links, so use the IDs for more distant links.
A journal sequence points to a main journal event. The proxy journal has its
own sequence. A returned invocation and a successful run are different facts.

For example, run this query in Perfetto's SQL tab to list the slowest finished
node attempts, including time spent waiting inside them.

```sql
SELECT name, ts, round(dur / 1e6, 2) AS elapsed_ms,
       EXTRACT_ARG(arg_set_id, 'debug.attempt') AS attempt,
       EXTRACT_ARG(arg_set_id, 'debug.outcome') AS outcome
FROM slice
WHERE name GLOB 'node *' AND dur >= 0
ORDER BY dur DESC
LIMIT 20
```

## Clocks and missing data

The runtime timestamps operations at their boundaries using nanoseconds since
boot, including suspend. Android samples use `elapsedRealtimeNanos()` on that
same clock. The trace includes wall-clock samples and their uncertainty for
orientation. Journal wall times and rounded phase totals cannot recover an
unknown start or end.

One file includes the recorded workers of a run. A matching run-scoped boot
identifier preserves the time between workers, including any overlap during
shutdown. A reboot or unknown boot identity starts a labeled display segment
beside the previous one. Compare durations within that segment. The space
between separate segments has no measured duration. Older 2.1 recordings
retain their original observations and may lack the newer phases and boot
identity.

Android polls available sensors about once per second while the foreground
observer is active. Thermal headroom has a ten-second minimum interval.
Battery temperature describes the battery. Poll times say when the app read
the API, which can return an earlier reading. A short operation may have zero
samples. Linux reads process RSS, peak RSS and system available memory from
`/proc` where available. For CPU scheduling, kernel sources and power rails,
use an additional [Android system capture](../integrations/evidence/ANDROID-PERFETTO.md).

| Per worker | Execution records | Hardware polls | Total storage |
| --- | ---: | ---: | ---: |
| Compact | 32,768 | 3,600 | 12 MiB |
| Extended | 262,144 | 24,000 | 96 MiB |

Android offers **Storage options → Storage limit** before a flow run.
Desktop uses Extended and prompt reruns use Compact. At most eight worker
timelines are retained per run. Execution and sensor data have separate byte
allowances within each limit. A byte allowance can fill before the count
limit. The writer rotates files at 4 MiB and uses a bounded queue. Look for
**Capture loss**, **Long poll gap**, **Incomplete coverage** and **Interrupted
capture**. A missing footer leaves final drop counts unknown. Unfinished
slices keep their open ends. Trace storage is independent of the execution
journal and the text archive.

## Keep and compare recordings

The trace contains run and worker IDs, authored names, model and source
digests where available, timing, outcomes and readings. Treat these as private
run data. Prompt text, replies, credentials, addresses, file contents and
tool arguments stay outside the trace. Export goes to the destination you
choose.

For per-worker CSV tables, open **Raw timelines** on Android and save a
worker's JSONL. The workstation converter reads both timeline versions and
produces `observations.csv`, `intervals.csv`, `capture.json` and a
`timeline.pftrace` for that worker. Follow the [hardware profiling
walkthrough](../integrations/evidence/ANDROID-HARDWARE-PROFILING.md#correlate-a-model-step-with-hardware-readings)
to select a model and compare readings before, during and after it.
