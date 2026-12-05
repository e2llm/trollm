# Inspect model-call evidence and declared tools locally

An existing run can tell you what was measured and which application inputs
can be checked against supplied bytes. An installable bundle can tell you which
tools its author granted. The commands below read local files. Neither a server
nor a cluster account is required.

For paired comparisons, the [evaluation guide](../integrations/evidence/README.md)
includes a labelled fixture, a native journal converter, a Qualcomm scorecard
importer and optional integrations for MLflow, Foundry and EvalHub. To capture
and replay actual tool-free requests with two local models, follow the
[disambiguation example](../integrations/evidence/examples/disambiguation/README.md). The [Helm chart](../deploy/helm/trollm/README.md)
can run the CPU desktop and flow reviewer in a Kubernetes project.

If you saved a content checkpoint from the diagnostic Android app, you can
select a model call from that JSON file, verify it against the installed
flow and prepare the request for another local model. [Replay a saved Android content checkpoint](../integrations/evidence/replay/README.md#replay-a-saved-android-content-checkpoint)

## Inspect an existing main journal

To compare whole runs, prepare a numerical summary from a completed run directory
or a published run ZIP. This example creates a private file on your workstation.

```sh
python3 integrations/evidence/execution_metrics.py \
  --archive examples/run-342/a04e/run-evidence.zip --output a04e-metrics.json
```

For loose files, supply the main journal as the first argument and add
`--proxy path/to/proxy.events.jsonl` when available. The summary records
call counts, measured timings and their coverage, the terminal outcome, and
the checksum and sequence coverage of each supplied journal. You can inspect
the JSON locally or import it into an MLflow experiment. [Track a completed execution](../integrations/evidence/delivery/README.md#track-a-completed-execution-in-mlflow)

```sh
python3 scripts/run_evidence.py /path/to/run/events.jsonl
unzip -p examples/run-342/a04e/run-evidence.zip '*/events.jsonl' | python3 scripts/run_evidence.py -
```

The report `trollm.model-call-coverage.v1` contains counts. `modelCallRecords`
counts observed main-journal records. It reports gaps in the sequence and
unknown or repeated model-call identities separately. A direct tool step counts
as an observed direct step, including a refusal before dispatch. For durations
and de-duplicated counts across the main and proxy journals use `run_metrics.py`.
The two journals have independent sequence numbers.
The verifier requires a single run identity and recognized main event types.
`runStartRecords` can exceed one if the process stopped before its first
snapshot. Some event types are shared between streams. Supply the original
main journal for comparisons.

`withPromptHash`, `withRequestContract` and `withResponseHash` count the facts
available for verification. `verifiedRequests` and `verifiedResponses` count
actual matches against explicitly supplied content. The historical A04e and
S21 archives contain 578 and 562 model-call records respectively, each with a
prompt fingerprint. A fingerprint alone cannot recover text. The verifier
makes no claim about unavailable content, device-equivalent inference, model
quality or whether an intended tool operation took effect.

## Record a model boundary in a Rust host

The SDK can opt in for **one executor instance**. No authored flow, model or
remote tool can enable these options. A fresh executor, including a cold resume,
starts with them off. Regular callers keep the existing model-call event shape.
Existing failure diagnostics retain their own data-handling policy.

```rust
// Extra fingerprints and numeric measurements, without retaining model text.
executor.set_model_call_receipts(true);
// Independently, if the operator has approved retaining sensitive text:
executor.start_model_call_capture(32, 1024 * 1024)?;
let status = executor.run_until_blocked()?;
if let Some(capture) = executor.take_model_call_capture() {
    // Examine retained_calls() / omitted_calls() without exposing the text.
    // The host can serialize this object to its chosen private destination.
}
```

While capture is active it also enables receipts. Taking the capture stops text
retention. Hash-only receipts continue only if enabled separately. The core
keeps raw samples in memory. Android and Linux app users get the standard run
journal. Capturing text requires the Rust host API. A host that saves samples
should obtain the operator's consent and create a new owner-only file in a
private directory outside the authoritative run.

A captured call refers to `{runId, eventSeq}` in the **main** journal. Samples
are collected only after the corresponding model-call record has been appended.
The API accepts 1–4,096 samples and 1 byte–8 MiB total UTF-8 text per capture.
The text limit covers prompts, grammars, stop strings and responses before JSON
escaping. Each sampled request can have at most 64 stop strings. An over-limit
call is omitted whole. `omittedCalls` counts omissions during that session.
Capture has a memory, serialization and journal-size cost when enabled. An
in-memory capture ends on process loss and does not participate in recovery.

An opt-in journal `model_call` includes the `taskRef`, existing prompt byte
length and SHA-256, and a grammar SHA-256 or explicit null. Its `modelIo`
object has format `trollm.model-io.v1` and records the requested `maxTokens`,
`maxDuration` (null or integer `secs` and `nanos`), ordered SHA-256 digests of
the stop strings, and the returned text's UTF-8 length and digest. On an adapter
error there is no returned response. Empty returned text has a valid digest
and length zero. Length and timeout finishes retain whatever text the slot
returned before any tool parsing. Fingerprints use exact UTF-8 bytes and
lowercase SHA-256. They can reveal equality or confirm a guess at a short
response. Treat the private journal accordingly.

`firstSampledTokenMs` is the monotonic time from entry to the native llama.cpp
`generate` method to sampling the first non-end token. It can be zero at
millisecond resolution. It is null when unavailable, including an end token
before output, and excludes loading outside that adapter. It overlaps preparation,
prefill and generation. It is neither an additional duration to add to those
phases nor a measure of when the user first saw readable text. `run_metrics.py`
adds this metric only when at least one supporting call measured it and counts
other calls as unknown.

## Verify supplied case data

```sh
python3 scripts/run_evidence.py /path/to/run/events.jsonl --capture /private/capture.json
```

The [model-call capture schema](../schemas/model-call-capture.v1.schema.json)
describes the `trollm.model-call-capture.v1` JSON object. It has `runId`, `calls` and
`omittedCalls`. Each call has `eventSeq` and a `request` object with `prompt`,
`grammarGbnf`, `maxTokens`, `maxDuration` and the ordered `stop` array. The SDK
also writes `responseText`, which is null when no response was returned. An
independent reconstruction may omit `responseText` when the original output
is unavailable. Its request can still be verified. With legacy events the
verifier can report `legacyPromptMatches` without claiming to have verified
unstored limits or replies. A recorded mismatching digest, altered limit,
wrong run, duplicate sequence or non-model reference makes the check fail.
The command prints no prompt, response, endpoint, run ID or digest.

The request is the executor's input to `ModelSlot`, before the slot's chat
template, tokenizer and BOS handling. Wrapper preparation may consume part of
the requested time. These receipts do not independently authenticate the
journal, validate native token IDs, or establish that an answer is true.

## Check recovered prompt, grammar or reply text

If you have candidate text for an old run, you can check it without supplying
generation settings. Give each prompt, GBNF grammar, stop string or reply its own UTF-8 file.
Matching uses its exact bytes, including spaces and line endings.

```sh
python3 scripts/run_evidence.py /path/to/run/events.jsonl \
  --content /private/prompt.txt /private/grammar.gbnf --list-matches
```

The optional `matchedContent` report counts model-call records with matching
prompt, grammar and response bytes. A prompt and grammar pair matches when the
prompt matches and the journal either specifies a matching grammar or explicitly
records an unconstrained call. An omitted grammar field stays unknown.
`distinctPromptAndGrammarPairs` counts repeated inputs once.
`reconstructableRequests` additionally requires a request receipt with the
token and time limits, and supplied bytes for every recorded stop string.
`--list-matches` includes the event sequences for each group within this
journal. Reply verification requires a recorded response digest and byte count.
Use `--capture` to validate a separately supplied full capture as above.

The command reads up to 4,096 regular candidate files with a combined limit
of 8 MiB. The report contains counts and, when requested, sequence numbers.

### Reproduce the two v342 examples

One prompt can be checked directly from the published files. This command
lists seven A04e calls whose input was the unchanged `preserve.md` text and
whose journal explicitly records that no grammar was used. The S21 journal
contains six such calls.

```sh
unzip -p examples/run-342/a04e/run-evidence.zip '*/events.jsonl' |
  python3 scripts/run_evidence.py - --content examples/run-342/flow/prompts/preserve.md --list-matches
```

The [historical input example](../crates/trollm-core/examples/v342_static_inputs.rs)
builds candidates from the distributed v342 flow. It covers literal prose tasks
and tool calls with an empty set of model-owned arguments. Verify the example
inventory first, then use a new candidate directory in local scratch space.

```sh
python3 scripts/check-run-examples.py
scratch=$(mktemp -d)
cargo run --locked -p trollm-core --example v342_static_inputs -- "$scratch/candidates"
for phone in a04e s21; do
  echo "$phone"
  unzip -p "examples/run-342/$phone/run-evidence.zip" '*/events.jsonl' |
    python3 scripts/run_evidence.py - --content "$scratch"/candidates/*
done
```

| Phone | Model calls | Calls with matching prompt and grammar | Distinct matched pairs | Verified original replies |
| --- | ---: | ---: | ---: | ---: |
| A04e | 578 | 511 | 18 | 0 |
| S21 | 562 | 495 | 18 | 0 |

Every match was a coder call. On each phone, 39 further coder calls and all
28 reasoner calls depended on run-specific bindings outside this reconstruction.
The original journals contain neither response fingerprints nor full request
receipts. These counts measure recovery of input bytes. Comparing model
decisions also requires explicit generation settings and a scoring rule.

### Sample the original coder on the one-grant cases

Seventeen of the distinct pairs have exactly one granted tool and an empty set
of model-owned arguments. They account for 993 recorded calls. With a local
copy of the GGUF pinned in `examples/run-342/models.json`, you can measure
each pair once. Use the candidate directory from the preceding example.

```sh
cargo build --locked -p trollm-models --features llama --example v342_coder_probe --target-dir "$scratch/build"
python3 crates/trollm-models/examples/v342/replay.py \
  --probe "$scratch/build/debug/examples/v342_coder_probe" \
  --model /path/to/the/pinned-coder.gguf --content "$scratch/candidates"
```

The POSIX host driver checks the model digest, the candidate bytes and the
joint frequency of each pair in each phone journal. It keeps the verified model
file open for the experiment and checks for replacement or edits. On Linux
with procfs, each child opens that same file through its inherited descriptor.
Each case starts a fresh native model process. The probe passes the matched
application prompt and GBNF to the ordinary llama.cpp slot, then parses the
returned fences locally. Its output records whether exactly one parsed call
had the declared tool and empty arguments. The summary distinguishes a parsed
match from a match that finished with a stop. Every attempted case counts,
including a length limit, timeout or process launch failure. A changed model
invalidates the comparison.

This exercise uses an 8,192-token context, temperature 0.1, top-p 0.9,
seed 42, up to 128 output tokens and an empty stop list. The generation
allowance is 60 seconds. A separate 60-second process limit includes model
loading and teardown. The reported measurements describe the machine running
the probe. The program invokes the model and the fence parser. It has no tool
gateway, and it leaves the original phone runs intact.

## Inspect the tool requirements of a bundle

```sh
cargo run --locked -p trollm-flow-review --example tool_requirements -- \
  apps/android/app/src/main/assets/flows/check-total.tar
```

The host example validates the installable archive with the viewer's existing
bundle readers. The [tool requirements schema](../schemas/tool-requirements.v1.schema.json)
maps nodes in the entry plan and
referenced child plans to task definitions. Each selected task lists its
execution mode and qualified tool names. Field names are grouped by fixed,
input and saved-variable binding. `modelFields: null` means the author left
model-owned fields open. `modelFields: []` explicitly permits none. A tool's
class is the authored root policy when declared and `unknown` otherwise.
The inventory distinguishes built-ins and runtime choices from remote tools.
It omits binding values, prompts, server URLs and live server schemas. Names
remain author-supplied data, so review the inventory before sharing it.
Setup can further require, fix or forbid arguments through
`input.toolArguments`. The inventory describes task grants and bindings.
Inspect the setup as well when reviewing calls a deployed flow can send.
Inspection grants nothing and never calls the declared tools.

For a synthetic end-to-end check of the Rust capture and Python reader, run
`cargo test --locked -p trollm-core --test model_call_evidence -- --include-ignored`
with Python 3 available. The ordinary Rust tests have no Python dependency.
