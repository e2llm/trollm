# Run a revised flow against recorded tool results

Suppose a flow read a page and updated a cart. You want to try a clearer
instruction and see what it changes, while leaving the cart alone. In 2.1,
record the source run’s tool calls, then run the revised flow on a workstation
with that recording. The models answer again. When the revised flow asks the
same tool the same question, the executor gives it the recorded reply.

Start with **exact replay**, the default. A new tool call or a different
argument stops the run at the first difference. That gives you a specific
step to inspect. The revised run has its own directory. Its grants, bindings,
budgets and output checks apply, and `flow.choose` selects a route in the
revised graph.

## Capture a source run

### Start from Android

1. Open a flow that uses tools, such as **Check a total**. Before tapping
   **Start run**, select **Save tool calls and results**. This is a separate
   choice from saving model prompts and replies.
2. When the run ends, reopen it from **Run history** and tap **Review tool
   recording**. Keep the displayed journal SHA-256 separately so you can
   check the copy on your workstation.
3. Choose **Save ZIP** and a private destination. The ZIP contains the
   original journal and the tool arguments, results and artifacts it
   references. Those can include the text of a private page or record.
4. Transfer the ZIP to your workstation. Set `SOURCE` to a new private
   directory and `JOURNAL_SHA256` to the hash shown on the phone.

```sh
SOURCE="$PWD/recorded-run"
mkdir -m 700 "$SOURCE"
unzip -q /private/trollm-tool-recording-RUN_ID.zip -d "$SOURCE"
```

### Start from the Linux desktop

On the desktop preparation screen, select **Save tool calls for replay**
before **Start run**. Each fresh run begins with recording off. A recovered
Start or a Resume keeps the choice you made for that run. Prepare any hosted
model and remote tool connections as you would for a normal run.

After the worker ends, use its run ID to find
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
