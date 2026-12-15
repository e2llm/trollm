# Find where a flow spent its time

Starting with 2.2.0, you can save a run as a Perfetto trace directly from Android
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

## View a recording in 2.3.0

On Android, choose **View timeline** beside the export action for a stopped
run or prompt rerun. Start with **Slowest steps** to see the longest finished
node attempts first. **Time order** shows the same selection by start time.
Tap a row for exact nanoseconds since boot, duration and available attempt
or token counts. Overlapping bars show work in progress at the same time.
For a single summary step, compare model loading, waiting, prefill and
decoding. The first sampled token is timed from this worker's capture start.

Each worker has a separate view. A shared boot clock allows a measured gap
or overlap. An unknown end stays open. The phone keeps up to 48 of the
longest finished intervals per group, with separate groups for steps,
tools, model calls, inference phases, waits and other work. It also shows
up to 12 unfinished starts, loss counts and hardware ranges over the worker.
A range describes available samples. It cannot establish what happened
between polls. Use the full file to inspect other events and exact samples.

In [Flow Editor](FLOW-EDITOR.md), choose **Traces → Open trace file…** and
select a local file. The browser loads Perfetto v59.1 on demand. Turn the
phone sideways to see more time on each track. Tap the run and then a
worker to expand its tracks. On short screens the viewer hides the overview
and, when needed, the status strip to make room for those tracks. Turn the
phone upright to see both again. **Close trace** returns to the editor
controls. The viewer reads the selected file in blocks
of up to 8 MiB on browsers that support stream transfer. The compatibility
path buffers at most 32 MiB. In both cases, the bundled viewer keeps the
recording out of its recent-trace cache. Reopen the original file to
inspect it again. Trace Processor needs additional memory
for its tables. If the device runs out of memory, keep the file and open
it on a larger machine.

Linux Desktop also offers **View in Perfetto** when the operator configured
a trusted viewer. Check the displayed URL. Your browser gives that viewer
the selected trace. It keeps the desktop login and API address out of the
message. The trace itself contains identifiers. [Configure the viewer](../apps/desktop/README.md#container-settings)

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
