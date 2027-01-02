# Compare evidence from a flow

Start with a recorded run, compare a flow revision on Linux and measure it
on the phone. The diagnostic and hosted guide connects those steps and shows
where MLflow and Inspect AI fit. [Follow the improvement loop](../../docs/DIAGNOSTIC-AND-HOSTED.md)

For a single phone run, the [Android hardware profiling guide](ANDROID-HARDWARE-PROFILING.md)
explains process, device and model-call measurements, the built-in known-answer
check, and optional lab tracing.

Use a labelled case pack to ask the same questions of two candidates. Each observation records one kind of evidence. The report shows semantic scores, execution checks and device measurements separately. All preparation and scoring commands below work with local files. They can run without an Android device or a platform account.

For a local check with JSON Lines, paired inputs, disposable simulated tools
or a report you can open in Desktop, follow [Test a flow revision](cases/README.md).

## Try the comparison

From the repository root, run the four synthetic purchasing cases.

```sh
cd integrations/evidence
python3 protocol.py examples/observations.jsonl --pack examples/cases.json --compare baseline candidate
```

The baseline answers two of four correctly and the candidate answers three. The candidate wins on two cases, loses on one and ties on one. The baseline timeout and candidate error count in their respective denominators. Four independent scenario labels and one repeat per case underlie the 25 percentage point difference. These scripted outcomes exercise the comparison and its adapters. They say nothing about the quality of a particular model.

A case has a stable ID, scenario, query, reference answer and rubric. The initial `exact-text` rubric compares literal Unicode text, including whitespace. Use it for a decision with a reviewed answer. Open-ended prose needs a separately validated rubric and evaluator. A case pack describes the question and target. Reproducing a native model request also requires its actual prompt, grammar, settings, model and adapter. [Case schema](../../schemas/evaluation-case-pack.v1.schema.json) · [Native request receipts and replay](../../docs/RUN-EVIDENCE.md)

For a coder choosing a tool or an authored exit, use the decision replay
runner. It presents the same captured request to each candidate and scores a
reviewed route name or calculator call. A worker selection can combine
decisions from several runs of the same installation. [Replay coder decisions](replay/README.md#offline-coder-decisions)

A diagnostic phone can run those same saved requests through a verified local
model. The operator can bring its timings and selected replies back to the
same workstation for scoring or prepare a reviewed provider export.
[Run saved calls on a diagnostic phone](replay/README.md#run-saved-calls-on-a-diagnostic-phone)

To inspect device fitness in MLflow, export the verified session's numerical
measurements. To grade responses already returned, stage the reviewed
case-results and comparison files for the recorded EvalHub provider. Both
tools also work with saved Linux sessions and keep the execution platform in
the evidence. [Optional delivery](delivery/README.md) · [Recorded evaluation](evalhub/README.md)

An observation has an ID, a source, an axis and a payload. A trial links an observation to a case-pack digest, case, candidate and repeat; include verified flow, model, settings and runtime identities when available. The `trollm.case-pack.v1` digest is SHA-256 over UTF-8 JSON with sorted object keys, literal Unicode and no insignificant whitespace. Case order and text count. Re-importing identical observations has no effect. Conflicting IDs, duplicate semantic results or mixed candidate pins fail validation. The reader also checks relationships across records, UTF-8 byte limits and numeric bounds. [Observation schema](../../schemas/evaluation-evidence.v1.schema.json)

| Evidence | What the report can tell you |
| --- | --- |
| Semantic quality | Correct and answered per attempted semantic trial, errors and timeouts, coverage for trials missing a semantic result, and the paired difference on shared case/repeat pairs. Unpaired trials are counted separately. |
| Execution integrity | Counts for each check, its source and the evidence used. A contiguous journal establishes sequence continuity. An acknowledged tool call leaves the external effect unknown until a separate observation verifies it. |
| Device fitness | Which source measured each metric and how often. The [paired measurement report](#compare-measured-performance-on-the-same-cases) summarizes repeated native or Android observations. Individual rows retain values, units, context and method. A missing measurement stays missing. Zero is a measured value. A vendor rate and a phone run keep distinct origins. |

To run two real candidates on the same tool-free decisions, follow the [eight-case disambiguation example](examples/disambiguation/README.md). It captures the actual application requests before comparing local GGUFs or evaluating a served model with Inspect.

## Compare measured performance on the same cases

The [paired report](compare_fitness.py) compares exact answers and measured call times, including time to the first sampled token. Use the host mode with a completed [native replay](replay/README.md). For Android, supply both reviewed candidate handoffs and the worker checkpoints from each run.

```sh
python3 integrations/evidence/compare_fitness.py host --pack cases.json \
  --compare baseline candidate --run private-replay --output host-comparison.json

python3 integrations/evidence/compare_fitness.py android --platform physical \
  --baseline-handoff baseline-handoff --candidate-handoff candidate-handoff \
  --baseline-run baseline/checkpoint.json baseline/worker/manifest.json \
  --candidate-run candidate/checkpoint.json candidate/worker/manifest.json \
  --output phone-comparison.json
```

Use `--platform emulator` for a translated Android run. The platform and optional `--process-start` describe the operator’s experiment. Starting a new app process can leave OS caches warm. Matching reported device and firmware fields identifies a hardware profile. Establish same-handset provenance from the experiment setup.

To compare two boards, run the same handoff on each and use `--vary device`. The report retains both hardware profiles, attempted outcomes and the timing subset with exact answers and equal token counts. [Device comparison and lab measurements](ANDROID-HARDWARE-PROFILING.md#compare-the-same-task-on-two-devices)

Repeat `--run` for distinct host replay repeats. On Android, repeat both run options for each additional pair. Group the chronological checkpoints of one run under one option. Optional matching [worker manifests](../../apps/android/README.md) must sit beside their original parts. They establish the archive budget for those workers. Without a manifest the budget is unknown. For a capture comparison using the same installation, add `--vary capture` and use distinct observed capture policies. Capture **Off** requires an independent whole-run observation.

Each result retains the attempted case count, finish reasons, exact matches and per-case measurements. A case missing on either side or repeated within a block stays in coverage and cannot enter that block's paired statistics. The report keeps all matched attempts and the subset where both produced a normally stopped response. Unknown execution settings, different recorded thread or batch settings, or differing preparation observations exclude the affected timing pair. Unreported preparation mode is identified on each call. Semantic results remain observable independently. Use separate reports for different process-start conditions.

P50 and P90 are nearest-rank observed values. Differences are candidate minus baseline on the paired cases. The percentage compares the two P50s on that same subset. A zero baseline or an unavailable measurement gives no percentage. `executorCallMs` measures the model call. `probeWallMs` includes the native child process. Compare output token counts when interpreting generation duration. The Android report gives sampled process PSS in bytes and thermal-status counts for each worker. These measurements cover the whole process.

Current native replay proofs pin the observation bytes. For an older proof, supply `--pins PROOF_SHA256 OBSERVATIONS_SHA256` from the retained checksum record for each `--run` to include its process wall time. Without these pins a legacy report matches trial identities and omits the separate process-wall measurement. The output contains case IDs, measurements and provenance hashes. The reviewed input files hold the prompts and replies.

## Read measured data from a native run

For a whole-run comparison, use `execution_metrics.py` with a completed
main journal and its optional proxy journal, or point it at a run ZIP.
It creates a local numerical summary that keeps the two streams' fingerprints
and sequence coverage. You can import summaries from several executions into
one MLflow experiment. [Prepare a whole-run summary](../../docs/RUN-EVIDENCE.md#inspect-an-existing-main-journal) · [Track a completed execution](delivery/README.md#track-a-completed-execution-in-mlflow)

From the repository root, extract one of the distributed journals. The following commands emit reviewed device labels, numeric measurements and references to original journal events. The converter validates the journal before emitting output.

```sh
unzip -p examples/run-342/a04e/run-evidence.zip '*/events.jsonl' |
  python3 integrations/evidence/native.py - --kind device --device-class A04e > a04e-evidence.jsonl
python3 integrations/evidence/protocol.py a04e-evidence.jsonl
```

The A04e and S21 journals contain 578 and 562 model-call records. Both have recorded executor, prefill and generation durations on every call. Neither supplies first-sampled-token timing or original semantic replies. Each contains eight mutation intents with linked results. Their external effects remain unknown to this importer. An event reference identifies a stream and sequence within a SHA-256-pinned journal. The converter reads the main stream only. Use the [numeric run summarizer](../../scripts/run_metrics.py) for aggregate timing and separate proxy coverage.

`executorCallMs` measures wall time at the model-call boundary. `preparationWaitMs` is the foreground wait. If preparation ran asynchronously, verification and load may overlap other work. Do not add those durations to infer total latency. `firstSampledTokenMs` and `firstVisibleTextMs` have different boundaries. `contextTokens` in native rows is the configured capacity, while `inputTokens` records measured input length. A model-call event can contain no measurements; its record still counts toward coverage.

## Import a Qualcomm reference

On a workstation, choose a Qualcomm AI Hub Models `perf.yaml` with LLM measurements, save it locally and record the catalog revision and SHA-256. Install the repository's [Python requirements](../../scripts/requirements.txt) for YAML parsing. For example, the pinned Qwen3-0.6B scorecard at the link below produces 80 configurations. Filtering its Galaxy S25 entries produces ten. [Qualcomm scorecard](https://raw.githubusercontent.com/qualcomm/ai-hub-models/c7fe94d781c21658f5363c2332e88ae142c0e74c/src/qai_hub_models/models/qwen3_0_6b/perf.yaml)

```sh
python3 integrations/evidence/qualcomm.py perf.yaml --revision v0.67.0 \
  --expect-sha256 cb84e56e24367d92f35df2e5f9de1863146c9a7879f5be963ad894f9d6b7ba9d \
  --device 'Samsung Galaxy S25' > qualcomm-s25.jsonl
python3 integrations/evidence/protocol.py a04e-evidence.jsonl qualcomm-s25.jsonl
```

Use catalog rows to shortlist configurations for device tests. The rows supply the vendor-labelled device, runtime, precision, requested compute, context and available prefill/generation rates. Catalog labels may group measurements from equivalent devices. QAIRT includes padding in its prefill count. [Benchmark definitions](https://github.com/qualcomm/GenieX/blob/v0.11.0/sdk/benchmark/README.md)

For a fresh measurement on a supported Snapdragon phone, record the SoC, runtime, model bundle, prompt lengths and cold/warm state. With a device-qualified Genie bundle and matching QAIRT runtime, `genie-t2t-run --profile` reports that configuration's time to first token and token rate. Measure trollm on the same handset for application latency, memory and interruptions. [Qualcomm on-device profiling](https://github.com/qualcomm/ai-hub-apps/blob/release/tutorials/llm_on_genie/README.md) [Strict Genie profile handoff](GENIE-PROFILE.md)

In the diagnostic APK, use **Manage flows → Genie device profile** to import the
verified envelope and original Genie profiler JSON from that phone. Both files
are verified locally. The saved envelope can be exported using **Save file** or
**Share profile**, or sent to a configured evidence receiver.
[Android import and export](../../apps/android/README.md#import-a-measured-genie-device-profile)

## Send a tested candidate to the diagnostic phone

Build a private handoff from the reviewed case pack and the actual GGUF. Put its
label, SHA-256, size in bytes, engine, context and sampling options in a model
descriptor using the same fields as a flow setup model. Supply either a
credential-free HTTPS model reference or `urn:sha256:<full-model-digest>` for
file-only installation. Record the selected flow revision and its fixed model
pins with the handoff. Retain the original source evidence and independently
reviewed labels for scoring.

```sh
python3 integrations/evidence/candidate.py create --pack cases.json \
  --model phone-model.json --weights candidate.gguf --output private-handoff
python3 integrations/evidence/candidate.py verify private-handoff
```

`candidate.json` identifies the complete installation, model and sampling
settings. Use its `installationSha256` when assigning a hosted operator
profile to the same archive. Transfer `flow.tar` to the diagnostic APK. The
phone uses the reviewed prompts; score the original labels separately. A
verified native capture, journal, selection map and original bundle can be
passed together to `candidate.py create` to preserve the effective per-call
bounds, source selection digest, event sequences and request fingerprints. Supply
the same five source options to `candidate.py verify` to recheck the original
journal and capture. Standalone verification checks the supplied archive and
references. The tool refuses a request whose native bounds or grammar cannot be
represented by the evaluation bundle.

For cases drawn from several Android runs of one installed flow, use the
[worker selection file](replay/README.md#use-original-requests-from-several-android-runs).
The creation and verification commands take the same three source arguments.

```sh
python3 integrations/evidence/candidate.py create --pack cases.json \
  --model phone-model.json --weights candidate.gguf --output private-handoff \
  --worker-sources selected-workers.json --original-bundle original-flow.tar \
  --original-bundle-sha256 "$FLOW_SHA256"
python3 integrations/evidence/candidate.py verify private-handoff \
  --worker-sources selected-workers.json --original-bundle original-flow.tar \
  --original-bundle-sha256 "$FLOW_SHA256"
```

The second command reopens each pinned archive and reports
`originalReceiptsRechecked: true` on success. The handoff records which
worker, event and request supplied each case, including the original finish.
Install `flow.tar` from the new handoff to try the candidate on Android.
For these handoffs the paired measurement report checks that both candidates
refer to the same original worker events. It records the handoff and selection
fingerprints. Use the verification command above to recheck the archives themselves.

For independent evaluation cases, add `--continue-on-case-error` at creation
to attempt the following case when a task hits its token limit or returns an
error. Each task gets one attempt. Case scores come from its model receipt.
A finished evaluation flow means it reached the end of the batch. Use the
same error policy for both candidates in a paired Android comparison.

After the explicit phone run, review the checkpoint before transferring it.
The following command counts stopped-answer fingerprint matches, omissions,
thermal-status samples and verified semantic results. A receipts-only
checkpoint can compare the digest and length to an exact reference without
reconstructing an answer. Full content can produce a portable scored trial
when the retained text matches the original receipt. The optional output
includes the selected questions, labels and verified replies.

Use `--handoff` to compare the executing installation’s manifest hash,
the selected model and sampling settings, and each observed application
request’s task identity, token cap, timeout and stop sequences. The report
counts the requests that were checked. A run budget can shorten an application
request, and that run needs separate comparison settings. Native context and
engine fields are cross-checked when measured. The model adapter’s internal
remaining deadline is outside this measurement. Available redacted
journal projections are cross-checked against the receipt. The report records
which calls rely on the checkpoint alone. Redacted or omitted response text
contributes to evidence coverage without a text score.

Use `--pack` for independent checkpoint analysis. Earlier checkpoints can
identify only the entry plan. `--handoff` requires the full installation pin.

```sh
python3 integrations/evidence/android_trials.py --handoff private-handoff \
  --candidate phone-a --diagnostic reviewed-checkpoint.json --output phone-results.json
```

[Receiver and optional downstream delivery](delivery/README.md) · [Qualcomm profile measurements](GENIE-PROFILE.md)

## Use the same labelled cases with another platform

Both projections use the same selected case pack, observations and rubric. They **include the selected queries, reference answers and available responses**. Choose files cleared for the intended recipient. The commands write a local document to stdout. Store real case exports in an access-controlled directory. The fixture outputs are suitable for a compatibility check.

```sh
umask 077
outputs=$(mktemp -d)
cd integrations/evidence
python3 providers.py foundry examples/cases.json examples/observations.jsonl > "$outputs/foundry.json"
python3 providers.py mlflow examples/cases.json examples/observations.jsonl > "$outputs/mlflow.json"
```

The Foundry projection produces a custom evaluation definition with an exact string check and prerecords the answered items. Its coverage section retains attempted trials without a response. The MLflow projection represents individual attempts, including errors and timeouts. The optional provider checks describe how to test serialization offline and round-trip the bundled fixture in a disposable MLflow experiment. [Provider checks](providers/README.md) · [Foundry precomputed evaluations](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation-datasets)

An optional [Helm chart](../../deploy/helm/trollm/README.md) runs the CPU desktop and flow reviewer in a project. It can be installed independently of these evidence tools.


[Optional delivery](delivery/README.md) prepares verified case-results archives,
stores selected Android exports and queues separately authorized MLflow or
EvalHub work.
