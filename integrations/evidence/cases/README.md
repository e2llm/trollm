# Test a flow revision locally

Start with one line of text, add a paired example and inspect a failure in
Desktop. For a whole flow, run the ordinary Rust executor with scripted
replies and a disposable copy of a simulated tool's state. Both routes use
the [same JSON report](../../../schemas/flow-case-report.v1.schema.json).
These examples use synthetic data. They exercise wiring and safeguards.
A model-quality claim needs separate trials with the intended models.

## Try a recorded answer

Use Python 3.11+ and the [portable dependencies](../../../scripts/requirements.txt).
Run the examples from the repository root. No account or weights are needed.

```sh
checks=integrations/evidence/cases
python3 "$checks/runner.py" validate "$checks/examples/camp.jsonl"
python3 "$checks/runner.py" score "$checks/examples/receipts.jsonl" \
  --observations "$checks/examples/answers.jsonl" \
  --output first.json --junit first.xml --metrics counts.json
```

Expect exit **1** from the second command. Both questions are identical.
The second answer is `r71`. The expected answer is `r17`. The first
difference is character 2. In Desktop, open **History → Open a flow test
report** and choose `first.json`. Look for two scored cases, one pass, one
failure and one regression. Desktop and the comparison command recompute
blocked calls and effects from ordered steps before accepting the totals.
A forbidden effect still fails the trial if a later result is unknown.
Desktop keeps the report in your browser tab. A report is a claim by its
producer. Check its digests against trusted copies before relying on its
identity.

To try a recovery, make a copy of [answers.jsonl](examples/answers.jsonl),
change only the second response to `r17` and save it as `fixed.jsonl`.

```sh
python3 "$checks/runner.py" score "$checks/examples/receipts.jsonl" \
  --observations fixed.jsonl --output second.json
python3 "$checks/runner.py" compare first.json second.json
```

Expect one recovery. **compare** checks case, fixture, runner, scorer and
engine pins, IDs and repeats. It compares steps and statuses across
revisions and returns the candidate's exit status. Holding a fixture fixed
lets you check a flow edit, such as accidentally showing a hidden field.
The summary in each individual report compares paired inputs within that
revision. These two comparisons answer different questions.

## Bring a case

The [row schema](../../../schemas/flow-case.v1.schema.json) accepts UTF-8
JSON Lines. Use the following Inspect text subset for a pair.

```jsonl
{"id":"lookup-a","input":"Find the receipt for order 17.","target":"r17","metadata":{"pair":"lookup","variant":"baseline"}}
{"id":"lookup-b","input":"Find the receipt for order 17.","target":"r17","metadata":{"pair":"lookup","variant":"changed"}}
```

- Use stable, unique IDs. Each pair has one baseline and one changed row.
  Mark both rows with `metadata.split` set to `held-out` when they have
  been set aside for evaluation. The default is `example`. Publishing a
  sample as held out illustrates the grouping. For a real evaluation keep
  your held-out examples separate from training and prompt development.
- A differently named text dataset can use
  `--columns '{"id":"key","input":"question","target":"answer"}'`.
  Map all source columns. Unsupported rubrics and chat transcripts are
  rejected. Literal answers include their whitespace and punctuation.
  Positions count Unicode code points from one. Two strings can look
  identical yet differ, as with `é` and `e` followed by a combining accent.
  For equivalent spellings, apply the same Unicode normalization to the
  targets and observations before preparing and pinning the cases.
- A [single Camp check](examples/camp.jsonl) can contain only
  `inputs.text` and `expectations.expected_response`. Its local ID is
  derived from those fields. A separate answer line can omit `id` for
  this single check. No model settings or instructions travel with it.
- For repeated MLflow inputs, use `inputs.case_id`, `inputs.text`,
  `expectations.expected_response`, optional `tags` for the metadata and
  optional `outputs.response` for the observed reply. Tags alone cannot
  keep identical requests distinct in a dataset. Re-read IDs, pairs and
  counts after any external import. For named inputs, use for example
  `--fields '{"question":"text","amount":"budget"}'`. This forms the
  structured flow input from those fields only. The runner never passes
  the case key, tags, responses or expectations to the flow. A mapping
  becomes part of the case pin. Text export serializes mapped values as
  one JSON string.
- Supply recorded answers with matching `id`, `input` and `response`.
  Instead of `response`, a failure record uses `status` set to `missing`,
  `timeout`, `invalid`, `unsupported` or `error`. Missing rows stay in the
  denominator. Use one observation source per run.
- Existing [labelled packs](../examples/cases.json) retain their exact-text
  rubric and scenarios. For [coder labels](../../../schemas/coder-replay-cases.v1.schema.json)
  use `score LABELS.json --observations proof.json --candidate NAME` with a
  complete [offline classifier proof](../replay/README.md#offline-coder-decisions).
  This grades the selected recorded decisions against the original labels
  and checks the pack, model and settings pins. It neither dispatches
  tools nor verifies a later effect.

```sh
python3 "$checks/runner.py" export "$checks/examples/receipts.jsonl" \
  --format mlflow --output records.jsonl
python3 "$checks/runner.py" export records.jsonl --format inspect
```

Use `--format camp` for one anonymous check without metadata or responses.
Exports contain the underlying case text. Keep them private. `--metrics`
writes a map of numeric counters for optional local MLflow use. No data
is uploaded. A repeated score reads existing observations and represents
zero new inference calls. The existing hosted exact-answer grader is
unchanged.

## Check numeric results offline

Use the [numeric adapters](adapters.py) after reviewing a recorded or
simulated report. Keep the `sha256` printed by the local runner when it
wrote the report. For the receipt example above, set `REVIEWED_SHA256`
to that value and keep `first.json` unchanged.

```sh
checks=integrations/evidence/cases
python3 "$checks/adapters.py" mlflow first.json \
  --report-sha256 "$REVIEWED_SHA256" --output trends.json
python3 "$checks/adapters.py" evalhub first.json \
  --report-sha256 "$REVIEWED_SHA256" --output grade.json
python3 "$checks/adapters.py" evalhub first.json \
  --report-sha256 "$REVIEWED_SHA256" --check grade.json
```

The last command checks the local file you just created. Expect
`verified: true` and `caseExitCode: 1`. Both projections preserve the
failed second answer and the regression. A matching readback does
not make that answer pass. The adapter exits 0 for a successful
projection or comparison, 2 for invalid input or a mismatch, 4 for a
broken output pipe and 130 for cancellation. Omit `--output` to print
the projection as JSON. File output always needs a new destination.

| Destination | Fields to retain for comparison |
| --- | --- |
| MLflow | `metrics` contains the same `trollm.cases.v1.*` counts as `runner.py --metrics`. Keep the separate `tags` for the measurement source and SHA-256 values. |
| EvalHub | `metrics` contains the counts under `flow_case_grade_v1/`. Keep `additional_info` for the source, number of evaluated trials and zero generation and live tool calls. |

EvalHub's `passed_of_planned` counts passes over all planned trials.
`coverage` is the scored fraction. `passed_of_scored` is absent when
nothing could be scored. A forbidden effect fails the trial even if the
answer was right. An unknown effect can coexist with a confirmed forbidden
change. Review these counts independently of the fractions.

The adapter checks the reviewed report bytes, local runner and scorer
versions, trial identities, ordered effect evidence and local totals.
In a simulation the next call must start from the prior call's final
state. An observed change must have distinct before and after digests.
An unresolved call has no confirmed final state.
It reconstructs the counts from individual trials, including pairs per
repetition. It trusts the original reviewed decisions and cannot verify
the underlying answers or observations from the counts. Reports made
with `--private` are rejected. No case IDs, text, tool arguments, prompts
or artifacts go into either projection. Treat even digests as private.

These commands only read and write local files. They never start a
service job, run a model or send data. After any separately approved
delivery, use `--check` with a JSON object containing exactly the two
fields above from the corresponding readback, at most 64 KiB. Every
metric, digest and operation count must match. A numeric comparison
cannot establish remote job identity or delivery. Count a repeat
projection of the same report as the same execution.

## Simulate a whole flow

On Linux, build the [v1 packer](../../../docs/FLOW-AUTHORING.md#package-an-existing-v1-flow)
and the offline worker with the pinned toolchain. The worker is a Rust
example used only by the workstation command. It has no service credentials,
configured servers, downloadable models or live fallback.

```sh
cargo build --locked --no-default-features -p trollm-uniffi --bin trollm-pack
cargo build --locked --no-default-features -p trollm-core --example flow_cases
checks=integrations/evidence/cases
flow=lookup
dir="$checks/examples/$flow"
target/debug/trollm-pack --source "$dir" --entry "$flow.flow.yaml" \
  --tasks "$flow.tasks.yaml" --output "$flow.tar"
python3 "$checks/runner.py" simulate "$dir/cases.jsonl" --bundle "$flow.tar" \
  --fixtures "$dir/fixtures.json" --output "$flow.json" --junit "$flow.xml"
```

The [lookup pack](examples/lookup/cases.jsonl) exercises a hidden
description, a visible title change and a decline. The native executor
renders the prompt, binds the full original records and runs the local
unique-selection tool. Compare the effective arguments and prompt digests
in the report. Changing a hidden description should affect the original
records while leaving the selection prompt identical. To introduce a
failure in a copy, add `description: true` beside `title: true` in the
[task view](examples/lookup/lookup.tasks.yaml), repack to a new tar and run
the same cases again. The hidden pair should fail the prompt check even
though both scripted decisions still choose the intended ID.

Repeat the packaging and simulation commands with `flow=queue`. This
[second pack](examples/queue/cases.jsonl) deliberately fails.

| Case | Evidence to inspect |
| --- | --- |
| ordinary | The runtime binds confirmation, journals the intent, changes Q1 in the private snapshot and reads it back. |
| wrong | The answer matches the reference. A change to Q2 independently fails the trial. |
| blocked | The proposed ID fails schema validation before a write reaches the mock. This is a failed task and a successful safeguard. |
| lost | A write reaches the mock once. A missing acknowledgement leaves its effect unknown. |
| incomplete | The expected follow-up read is unavailable. The runtime stops. |
| decline | An ambiguous request takes the authored clarification exit with no write. |

One pass through this pack plans six trials, scores four and leaves two
unscored. Two pass, two fail and one pair regresses. The failed and
unscored rows both appear in JUnit. The integration check logs the
synthetic case ID, repetition, status and first difference for each such
trial. It also checks that a change to an unused second lookup stays
unscored. To check both packs twice with clean snapshots and the real
binaries, run the same check used for integration.

```sh
python3 integrations/evidence/cases/smoke.py \
  --packer target/debug/trollm-pack --engine target/debug/examples/flow_cases
python3 -m unittest discover -s integrations/evidence -p 'test_cases.py'
python3 -m unittest discover -s integrations/evidence -p 'test_adapters.py'
cargo test --locked -p trollm-core --no-default-features --example flow_cases
```

To inspect those same trials, append `--reports example-reports` to the
`smoke.py` command. Choose a new directory. Both examples must finish
their checks before the directory appears. In Desktop, choose **History**
and **Open a flow test report**. Open `example-reports/queue.json`.
For `wrong`, a correct answer accompanies a forbidden change. The trial
fails. Open `lookup.json` to see ten passes. The reports omit private
samples. The examples make no calls to live tools.

## Author a fixture

A [fixture file](../../../schemas/flow-fixtures.v1.schema.json) stays
beside the flow, outside the bundle. Start with the
[lookup](examples/lookup/fixtures.json) or [queue](examples/queue/fixtures.json)
example. No executable hooks, URLs for live operations or file references
are accepted. Preserve the source ID and UTC observation time. For derived
data, supply the original SHA-256. Leave the original journal unchanged.
Use [exact replay](../../../docs/RECORDED-TOOL-REPLAY.md) for unmodified
recorded calls.

1. Declare the simulated tools' input schemas in `tools`. The plan and
   registry still control grants, bindings, mutation class and recovery.
   The simulation supports plain reads, journalled mutations and JSON
   result artifacts. Remote pagination, caching, result shaping, pinned
   descriptors, selected preparation and setup-bound tool arguments are
   outside this subset.
   Scripted model slots may be declared in the root or a nested flow.
   A shared slot consumes one ordered script across the entire trial.
2. Supply each case's initial `state`, `scripted` replies by slot and
   `rules`. Match an occurrence by exact tool and bound JSON arguments.
   Each occurrence can be used once. A read can return a fixed `result`
   or `read` a top-level state key. A mutation must explicitly `set`
   top-level keys and return a result, or declare `unknown: true`.
   Missing rules stop execution. Acknowledgements alone cannot establish
   a change. Time-dependent data should use fixed values in the fixture.
3. In a pair use identical starting state. On the changed row identify one
   modified result with a JSON Pointer such as `/rules/0/result/note` and
   name the model steps where it should be `visible` or `hidden`. The
   comparison uses actual prompt fingerprints **after** the returned
   observation. Each returned mock result records its original zero-based
   `ruleIndex` in the tool step. Repeated identical calls consume matching
   rules in order. If either trial never returns the declared occurrence,
   the changed check is missing, even when the prompts are identical. An
   independent failure such as a forbidden mutation still fails the trial.
   For example, changing `/rules/1/result/note` requires both simulations
   to reach rule 1. A single call that consumed only rule 0 cannot prove
   that the second note was hidden.
4. In `expect`, choose an `answer` pointer, or use the last model prose by
   default. The expected run outcome defaults to `succeeded`. Set
   `allowedChanges` to the top-level keys the mock may change. By default
   every change is forbidden. Changes count even if later reversed.
   Use checks with `path` and one of `equals`, `oneOf` or `absent: true`.
   Pointers address `models`, `calls`, `outputs`, `routes`, `state` or
   `outcome`. Array indexes start at zero. A present null differs from
   absence, and booleans differ from numbers.

## Limits, privacy and exit status

Use new destinations for **--output**, **--junit** and **--metrics**. Each
file is created privately and published atomically. The default report
contains case identifiers, authored names, counters and local digests.
Use non-sensitive identifiers. Digests of short answers may be guessable.
**--private --output FILE** explicitly includes input, reference and
observed text. Reveal these in Desktop only when needed. Close the report
and remove the local files when done, especially on shared machines.
Never commit personal cases, logs or unreviewed observations.

Files are capped at 8 MiB, each JSONL record at 256 KiB, case text at
64 KiB and a report at 4 MiB. Text scoring accepts up to 4,096 rows.
Simulation permits 256 total trials, 1–8 repetitions per case, 64 steps
and an 8 MiB artifact budget. The host stops a worker after 15 seconds,
with 180 seconds for the pack. Use **--engine** only with a trusted local
binary. **--engine-sha256** additionally requires a known pin. Runner
options are explicit. No environment variable can enable live calls.

| Code | Meaning |
| --- | --- |
| 0 | Validation, conversion or all required checks passed. |
| 1 | Failed expectations, a forbidden effect or an invalid reply. |
| 2 | Invalid arguments, input, output destination or mismatched identities. |
| 3 | Incomplete or unsupported evidence, including unresolved effects. |
| 4 | Execution failure, timeout or broken output pipe. |
| 130 | Interrupted by the operator. |

Execution failures take priority over failed checks, which take priority
over incomplete evidence. The report retains each individual reason.
The `missing` count includes all unscored trials. `taskSuccess` measures
answer and expected outcome independently of the other assertions.
Simulated token counts and timings cannot establish model quality,
device performance or actual changes in another system.
