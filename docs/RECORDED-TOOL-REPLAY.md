# Run a revised flow against recorded tool results

Suppose a flow read a page and updated a cart. You want to try a clearer
instruction and see what it changes, while leaving the cart alone. First,
record the source run’s tool calls, then run the revised flow on a workstation
with that recording. The models answer again. When the revised flow asks the
same tool the same question, the executor gives it the recorded reply.

Start with **exact replay**, the default. A new tool call or a different
argument stops the run at the first difference. That gives you a specific
step to inspect. The revised run has its own directory. Its grants, bindings,
budgets and output checks apply, and `flow.choose` selects a route in the
revised graph.

To isolate a single choice without a previous run, try the
[synthetic help desk ticket walkthrough](../flows/examples/selection-tickets/README.md).
It builds a read-only probe from original records, a question and prose advice.

## Capture a source run

### Start from Android

1. Open a flow that uses tools, such as **Check a total**. Before tapping
   **Start run**, select **Save tool calls and results**. This is a separate
   choice from saving model prompts and replies.
2. When the run ends, reopen it from **Run history** and tap **Review tool
   recording**. The dialog shows the file count, size and journal SHA-256.
   Keep that digest separately in a trusted location so you can verify your
   recording on the workstation. In single-flow mode, use **Owner exit**
   and confirm the screen lock to return to ordinary history.
3. In 2.4, choose **Reveal arguments and result** for an individual call, and
   **Reveal saved result artifact** to inspect one of its saved files.
   Use **Hide call details** to return to the list. The 2.3.0 dialog showed
   the file count, size and digest only. Review the contents for private data.
4. Choose **Save ZIP** and a private local destination. The ZIP includes the
   original journal and its verified tool evidence, including complete retained
   values beyond the preview limits and binary files.
5. Transfer the ZIP to your workstation. Set `SOURCE` to a new private
   directory and `JOURNAL_SHA256` to the digest you kept from the phone.

```sh
SOURCE="$PWD/recorded-run"
mkdir -m 700 "$SOURCE"
unzip -q /private/trollm-tool-recording-RUN_ID.zip -d "$SOURCE"
```

The 2.4 recording review shows 12 calls per page with **Previous** and
**Next**, up to 4,096 call rows. Additional rows are identified as omitted
from the preview. Each text reveal shows up to 8 KiB of valid UTF-8 and
indicates truncation, empty data, binary material or an unavailable capture.
The source recording admits files up to 16 MiB each, up to 128 MiB of
referenced tool evidence across at most 4,096 files, plus a journal up to
32 MiB. A failed or incomplete original call may have missing evidence.
The ZIP staging limit is 164 MiB. Allow space for the temporary ZIP and
your destination copy.

Review and local saving work offline with a completed recording already
on your phone. The app keeps previews in the current review screen and
excludes the revealed content from saved UI state, diagnostic events
and telemetry. The ZIP is staged privately, with every reviewed entry
and the journal checked by length and SHA-256 again before publication.
If verification fails, the app closes the review. Inspect the source run
before opening the review again. If the app has lost your review while the document
picker was open, review again before saving. A failed destination write
may leave an incomplete file if the document provider cannot remove or
empty it. Check the chosen location before retrying.

The journal pin is a consistency check for the bytes you reviewed, so
keep it independent of the transferred ZIP. The preview is limited in
size and the ZIP can contain private content in tool calls, evidence
and the journal, including credentials embedded in arguments or returned
text. Choose a trusted local document location, check the complete
archive before forwarding it, and keep access restricted on the
workstation. [Data on Android](ANDROID-DATA.md) ·
[Saving tool evidence](ANDROID-FLOW-SHARING.md#saving-tool-evidence-on-android)

### Start from the Linux desktop

On the desktop preparation screen, select **Save tool calls for replay**
before **Start run**. Each fresh run begins with recording off. A recovered
Start or a Resume keeps the choice you made for that run. Prepare any hosted
model and remote tool connections as you would for a normal run.

### Replay a revision in Desktop History

1. Start a fresh run with recording enabled and local models. Wait for it
   to finish. Import the revision to test into the same Desktop library.
   Keep the flow ID and give a changed revision its own entry plan version.
   You can also select the original revision to see whether the model makes
   the same decisions a second time.
2. Open **Run history** and the run marked **Tool recording**. Choose
   **Replay with revision**. Desktop checks the saved input, installed
   sources, settings, closed journal and captured files against locally
   retained SHA-256 values. Choose **Revision to test** and review the
   original input, model settings and both installation digests.
3. Choose **Start replay**. A separate worker runs the revised tasks and
   prompts with the saved effective input and original local weights,
   context and sampling. It never connects to an MCP server or uses live
   tools. A model can still choose an authored route. **Cancel run…**
   stops this worker and leaves the original unchanged. If the flow pauses,
   cancel and try a revision that can complete without pausing.
4. Open the new run's **Replay comparison**. Read **First differences**,
   check matched and unused results and compare both routes, reports,
   model calls, finish reasons, tokens and time. A changed tool argument
   stops exact replay. Compare the two fingerprints and choose **Reveal
   arguments and result** on the corresponding original call to inspect
   its private text preview, bounded to 8 KiB per field. **Hide call
   details** closes it. Simulated writes have no new effect. Investigate
   any uncertain original write separately before attempting another one.

**First changed model request** can appear even with the original
revision and input. A remote tool may have supplied its argument schema
only after the first model request. Replay has that saved schema from
the start. [Check how this affects the comparison](#why-the-first-model-request-can-change).

Replays need a closed recording created by a Desktop build that saved
its own receipt under `trollm/desktop-replay-pins/`. Keep the original run
and installed revisions. The host trusts its local data directory.
Older recordings without trusted receipts and imported ZIP files cannot
start a History replay. A changed input contract must still admit the exact
saved value. Restore missing original models through flow preparation,
then refresh. Hosted model runs and revisions requiring different model
slots cannot use this path. Desktop permits exact replay only.

To run the separate workstation command, use the original run ID to find
`trollm/runs/<run-id>/` under the desktop data directory. Compute
`sha256sum "$SOURCE/events.jsonl"` from the original directory and keep the hash
separate. Use the recorded-tool replay command below with that directory and
hash. The recording stays in the private run directory.

### Start from the workstation command

Use the `trollm-recorded-flow` workstation command from the repository. Add
`--features llama` to run installed local GGUF models. Supply an explicit model
file and its SHA-256 for each declared slot. The command uses the largest
authored context for that slot and the local llama.cpp backend's default
sampling settings. It has no hosted model configuration or model downloads.

Use `--help` for an offline direct-calculation example. `--version` reports
the build, recording and comparison formats. Run with stable, trusted local
sources. Each text file can be up to 32 MiB. Flow, task and prompt sources
together can be up to 64 MiB. Supply each single-value option once. For a
scripted wiring check, use `--scripted` with a JSON object mapping each model
slot to its array of text replies, and omit all `--gguf` options. Only
`--bearer` uses an environment variable to authorize a specific endpoint.

Each operation prints one JSON result on stdout. Diagnostics use stderr.
Exit 0 means successful execution, inspection or comparison. Exit 1
means a recorded or replayed run stopped without success. Exit 2 indicates
an invocation, setup, evidence, execution or output error. If output is
lost, check the new run directory before retrying any operation with
possible effects.

```sh
cargo run --locked -p trollm-core --features llama --bin trollm-recorded-flow -- \
  record --flow /private/mission.flow.yaml --tasks /private/mission.tasks.yaml \
  --input /private/input.json --work /private/work \
  --gguf "coder=$CODER_SHA256@$CODER_GGUF" \
  --gguf "reasoner=$REASONER_SHA256@$REASONER_GGUF"
```

Use the same input shape the flow normally receives. Flows with `fromInput`
bindings need a JSON object. Other flows can read a plain text file. `record`
performs the original operations under the normal gateway. For a remote MCP
server, specify its exact approved HTTPS endpoint with `--server ALIAS=URL` and
one of `--bearer ALIAS=ENV_VAR` or `--anonymous ALIAS`. The bearer comes from
that environment variable and stays in the gateway.

The command prints `runDirectory` and `journalSha256`. Keep both and retain the
whole closed run folder, including `events.jsonl` and `tool-recording/`. The
capture stores effective tool arguments, tool input schemas and restrictions,
model-visible results, and copies of each result artifact and its completeness
metadata. Repeated writes to the same artifact name retain separate copies.
Tool arguments and results can contain private data, so enable this capture
only for material you can retain and keep the folder in private storage.

The journal SHA-256 pins its call and result references, which in turn pin the
private evidence files by size and SHA-256. Keep the pin from the trusted
capture separately from any copy you receive. An old run with only argument
hashes, final versions of overwritten artifacts or redacted results cannot
establish a complete replay. This includes the published v342 archives. An
incomplete per-call capture is reported as unavailable, and a damaged pin
stops source verification. A run must have reached a terminal outcome. A
terminal failure can still retain earlier complete reads.

## Inspect and replay

```sh
cargo run --locked -p trollm-core --bin trollm-recorded-flow -- \
  inspect --source "$SOURCE" --journal-sha256 "$JOURNAL_SHA256"

cargo run --locked -p trollm-core --features llama --bin trollm-recorded-flow -- \
  replay --source "$SOURCE" --journal-sha256 "$JOURNAL_SHA256" \
  --flow /private/revised.flow.yaml --tasks /private/revised.tasks.yaml \
  --input /private/input.json --work /private/work \
  --gguf "coder=$CODER_SHA256@$CODER_GGUF" \
  --gguf "reasoner=$REASONER_SHA256@$REASONER_GGUF"
```

The default matches exact server and tool names and the full effective argument
object after the executor has applied its bindings. Object key order may vary.
Array order and JSON value types matter, so `7` and `"7"` are different.
Identical calls consume their source occurrences in journal order. An exhausted
occurrence, failed original call without a result, new tool or changed arguments
stops the run before authored error recovery. Default replay does not perform
MCP discovery, native preparation or tool dispatch.

- Add `--reuse-previous` to let a changed call reuse the only recorded occurrence
  of the same tool. If that tool was called multiple times, inspect its
  `resultSeq` values and use `--use-previous SERVER.TOOL=SEQ`. Exact matches
  take priority, and each source occurrence can be used once. The substituted
  response can describe a different input even though its shape is valid.
- Add `--live-tool SERVER.TOOL` to admit a read to the ordinary gateway when
  the tool is new, arguments change, or you've used all identical recorded
  observations. A remote tool also needs an explicit `class: read` policy
  in the revised flow, its approved HTTPS endpoint and connection settings.
  Verify that the service implements that read contract. Failed and uncertain
  original calls stop at their evidence boundary.
- Add `--live-mutation SERVER.TOOL` to allow that specific ordinary mutation,
  including after replayed reads. Those observations can be stale or describe different
  arguments. The journal records the explicit permission and whether historical
  observations preceded the write. A simulated write or an unresolved mutation
  still fences live mutations. For the named mutation, this option takes
  priority over generic changed-argument reuse. An exact match still replays
  its recorded occurrence.

Selected operations that require native preparation or a guarded effect lease
are unavailable. A source result cannot grant a fresh lease, and the replay
refuses a selected call before preparation or fallback. Run that operation in
its normal installed environment when you need the real effect. Replay also
requires the same tool policy and task result artifact destination. Generated
artifact paths in the returned tool content point into the new run. Arguments
that include a changed path still differ as JSON strings.

## Compare the runs

The summary reports fresh model calls, exact recorded results, changed-argument
substitutions, simulated mutations and ordinary gateway fallback. `events.jsonl`
records the original result sequence, original and actual argument SHA-256 values,
and source provenance for each replayed result. A recorded write is labeled
`simulated` and creates no fresh mutation intent. A returned live mutation
response and an unknown live mutation outcome remain distinct. A positive tool
response alone does not establish that a service applied the intended change.

The revised run's artifacts, transitions and final outputs are under its own
run ID, outside the source. Its first journal entry and CLI summary retain the
verified source journal SHA-256. Compare the results against your expected behavior. The replay command exits
with code 1 when the revised run fails or pauses and code 2 for invocation or
evidence errors. To try a different revision or policy, start a fresh replay.

### Compare two pinned journals

The workstation command can also read an exact replay after it finishes.
Use the original recording folder and its trusted journal digest. Set
`REPLAY` and `REPLAY_SHA256` to the `runDirectory` and `journalSha256`
reported by the separate replay. Keep both digests independently of the
directories they identify.

```sh
cargo run --locked -p trollm-core --bin trollm-recorded-flow -- \
  compare --source "$SOURCE" --journal-sha256 "$JOURNAL_SHA256" \
  --replay-dir "$REPLAY" --replay-sha256 "$REPLAY_SHA256"
```

This read-only operation works without weights, credentials or an MCP
connection. It checks the source recording and both closed journals,
including their relationship, recorded occurrences, effective argument
fingerprints and mutation markers. It rejects live fallback and
changed-argument substitution. A paused run without a terminal journal
cannot yet be compared.

Read the `trollm.exact-replay-comparison.v1` JSON locally.

- Check each run's `outcome` first. A valid comparison can describe a
  failed replay. Use `firstReplayStop` to find its node and event. If
  the tool and arguments match but the result is unavailable, check
  the task's [result destination](TASK-RESULT-ARTIFACTS.md). Changing
  `resultArtifact` stops replay before it publishes the original result
  under a different name. The comparison counts that result as unused.
- The `sourceCalls` and `matches` arrays link original request and result events to replay
  results. Identical calls consume distinct original occurrences. A new
  route can leave some results unused. Simulated writes have no external
  effect. An uncertain original write stays uncertain. The first changed
  position in the tool sequence is `firstToolDifference`. A difference in
  order can still reuse an exact result from a different position.
- `firstTransitionDifference` compares the two sequences of authored
  transitions. A `flow.choose` decision can change a route without
  consuming a recorded response. `firstRequestDifference` compares the
  model calls in order by node, slot, prompt fingerprint and grammar.
  When prompt pins are missing, `promptPinsAvailable` is false and the
  comparison leaves that difference unavailable.
- Model call counts, finish reasons, token totals and elapsed model time
  describe model work only. Inspect each run's `requests` and `route`
  arrays for individual steps. A missing counter leaves that total null.
  The entry digest alone cannot identify every prompt, registry, model
  or setting. Keep the two manifests and model settings for a fair test.

The report omits prompts, replies, arguments, result contents and raw
errors. Treat the remaining run IDs, digests and authored labels as
private. Inspect final outputs separately to judge whether the revision
actually improved the result.

### Why the first model request can change

Suppose a remote read requires an `id`. On the first run the model can
choose the tool before the gateway has fetched its catalog. The gateway
learns the schema when preparing the call and validates the arguments.
The recording saves that schema with the call. It does not record which
schemas the model could see at each earlier step.

During replay, saved schemas for granted tools can guide the model from
the start, including schemas from later calls. The first prompt can
therefore include a hint about `id`, and the generation grammar can
require that field. Both fingerprints in `firstRequestDifference` can
change with the same revision, input and model settings. Exact replay
still supplies only matching recorded results and never contacts the
remote service.

To check an edit, replay the original revision against the same recording
first. Compare that run with the revised replay. Check the actual tool
arguments, route and outcome before attributing a difference to the edit.

### A runnable comparison with check-total

The [check-total starter](../flows/starters/check-total/) uses a coder to select
amounts, an authored calculator call to compare the saved sum against the
budget, a tool-free reasoner, and a final coder report. The integration test
records the shipped flow with two items costing `39.99` and `40.10` and a budget
of `80`. It revises the sum step's prompt supplement and the scripted report,
then runs the same command in default replay mode.

```sh
CARGO_BUILD_JOBS=2 cargo test --locked -p trollm-core --test recorded_tools \
  workstation_cli_replays_real_check_total_flow_and_its_overwritten_calculator_artifact
```

The fixture expects `80.09` for the sum, `greater` for the calculator comparison,
two recorded tool results, no fallback and three fresh scripted model calls.
It verifies that the revision gets its own report and the direct comparison
uses the sum from the first recorded artifact, even though the original run
later overwrote that artifact name. The test uses scripted replies and the
real local calculator. Use your intended local models to evaluate prompt
quality on reviewed observations.
