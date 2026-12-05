# Evaluate the disambiguation cases with EvalHub

The optional Inspect task reads the [authored case pack](../examples/disambiguation/cases.json) and sends each query as one user message. It grants no tools. Inspect compares the returned text to the case's independent reference using literal string equality. A normally completed answer is eligible for a match. Truncated responses, errors and timeouts count in the denominator.

## Run in an EvalHub project

Use an EvalHub project with an installed `inspect/custom` benchmark, a CPU model endpoint dedicated to the evaluation, and an identity authorized to submit and read the project's jobs. Set `parameters.task_args.model_alias` to the exact name served by the evaluation endpoint. The example defaults to the Qwen3.5-0.8B alias and sends requests through EvalHub's loopback model proxy. Verify the model checksum on the server and use a scoped Kubernetes Secret for model authentication.

Put `disambiguation_task.py` and the authored case pack as `cases.json` at the root of a PVC. Place `integrations/evidence/protocol.py`, `scripts/run_evidence.py`, and `scripts/run_metrics.py` below that root at their repository-relative paths. Single tenancy runs jobs in the EvalHub instance's namespace, so place the PVC and model Secret there. Keep the endpoint's own deployment isolated. The PVC is mounted read-only at `/test_data`. [EvalHub API](https://eval-hub.github.io/eval-hub/) · [Single tenancy](https://eval-hub.github.io/architecture/single-tenancy/)

Submit one benchmark with `id: inspect/custom`, `provider_id: inspect`, and `test_data_ref: {type: data_set, pvc: {claim_name: <input-pvc>}}`. Set the model URL and Secret reference. Set the following fields on the benchmark.

| Field | Value |
| --- | --- |
| `parameters.task` | `/test_data/disambiguation_task.py@disambiguation` |
| `parameters.task_args.case_pack_sha256` | Canonical case-pack SHA-256 |
| `parameters.num_examples` | All eight cases |
| `parameters.sandbox` | `none` |
| `parameters.max_tasks` | `1` |
| `parameters.timeout_s` | An explicit wall-clock bound |
| `primary_score.metric` | `exact_text/accuracy` |

Enable `parameters.task_args.write_adapter_log` for the reviewed synthetic pack when collecting sample receipts from the adapter workload log. The task checks the pack's exact digest before enabling this mode. Preserve lines prefixed with `TROLLM_INSPECT_CASE ` and read the terminal result from the EvalHub API before deleting the temporary job. For other packs, keep raw answers in an access-controlled Inspect artifact.

## Pin the serving request

Without an explicit profile, the task still sends a 64-token cap, temperature 0, top-p 1 and seed 42, with a 20-second HTTP socket timeout. To select different values, supply both `parameters.task_args.request_profile_json` and `request_profile_sha256`. For example, the following is the canonical UTF-8 JSON string for a 24-token request with a 120-second socket timeout and no seed override.

```json
{"format":"trollm.evalhub-request-profile.v1","maxTokens":24,"requestTimeoutSeconds":120,"seed":null,"temperature":0.0,"topP":1.0}
```

Hash the exact string above without its final newline. The task recomputes the canonical hash even when Inspect has already decoded the argument as JSON. A seed can be null or an integer from 0 through 2147483647. The task accepts 1–1024 maximum tokens, temperature 0–2, top-p greater than 0 and at most 1, and a 1–180 second socket timeout. The adapter always sends one user message and requests a nonstreamed answer. Keep an independent benchmark wall-clock bound in `parameters.timeout_s`.

Read the completed job back from EvalHub and compare both task arguments with the submitted strings. Serving context size, chat-template behavior, backend, effective stop conditions and on-device deadlines are separate measurements. For a new case pack record the terminal job and aggregate score from the API with raw adapter-case logging disabled.

## Reconcile results offline

Save the content of each case receipt after the log prefix as one JSONL row. Save a JSON receipt with the API job ID in `jobId`, completion `state`, `casePackSha256`, `caseResultsSha256` over the saved JSONL bytes, `numExamplesEvaluated`, and the benchmark `metric` object with its `name` and `value`. Record `modelAlias`, verified `modelSha256`, `servingRuntimeRevision`, `evalhubVersion`, `settings`, and `settingsSha256` over the canonical settings JSON.

Run the verifier from the repository root with paths to the saved case results and receipt.

```sh
python3 integrations/evidence/evalhub/reconcile.py \
  integrations/evidence/examples/disambiguation/cases.json case-results.jsonl receipt.json
```

The verifier checks for exactly one result per authored case, compares each score against the independent reference, and uses the shared evidence protocol to reconcile the denominator and accuracy with EvalHub. Add `--observations` to emit protocol JSONL. Use `--candidate` for a readable label and `--repeat` to distinguish repeated jobs using the same model and settings.

The standard evidence tests cover offline reconciliation. With the optional Inspect SDK installed, the same test command also checks the task against in-memory model responses.

## Grade recorded results offline

Use `recorded_task.py` to grade an existing frozen replay. Inspect compares the
archived response with the held reference using exact equality. For coder cases,
both values are normalized decisions. The pinned host classifier produced the
archived decision from the model's saved reply during `frozen.py score`. For
reasoner cases, the archive carries the recorded response text. The scorer
checks that text against the original reply fingerprint. It grants no tools and
makes no inference requests.

Use [frozen replay scoring](../replay/README.md#run-saved-calls-on-a-diagnostic-phone)
with `--recorded-provider NEW_DIRECTORY` to stage `case-results.json` and
`comparison.json` together. The comparison binds the exact archive SHA-256 and
preserves coverage omitted by the portable archive. Verify both exact file
hashes and select a candidate and its model SHA-256 from the frozen replay before
staging the input. Only stage reviewed engineering evidence with approved
content. The archive contains queries, held references and recorded replies or
normalized decisions.

Run the portable verifier from the repository root before staging.

```sh
python3 integrations/evidence/evalhub/recorded.py /path/to/recorded-provider \
  --archive-sha256 "$ARCHIVE_SHA256" --comparison-sha256 "$COMPARISON_SHA256" \
  --candidate "$CANDIDATE" --model-sha256 "$MODEL_SHA256"
```

The verifier prints the tested archive, comparison, case pack, source and
classifier hashes. It prints counts for the full plan, confirmed model calls,
known host outcomes and independently scoreable outcomes. Coverage is the
independently scoreable count divided by the planned count. The numerator of
accuracy counts exact answers, and its denominator includes observed
invalid replies, timeouts and other failures. Unsupported, unconfirmed, missing
and withheld cases keep their own counts. A host fingerprint-only verdict
contributes to the known host count. Exact-text accuracy is `null` when zero
cases can be scored independently. The primary score is the number of
independently confirmed exact answers divided by the number of planned cases.
An unscored case adds no confirmed answer and retains its own outcome count.

For local Inspect SDK verification, mount the two data files read-only at
`/test_data` and use the shipped task from a trusted checkout.

```sh
INSPECT_NO_TELEMETRY=1 inspect eval \
  integrations/evidence/evalhub/recorded_task.py@recorded --model none \
  -T archive_sha256="$ARCHIVE_SHA256" -T comparison_sha256="$COMPARISON_SHA256" \
  -T candidate="$CANDIDATE" -T model_sha256="$MODEL_SHA256"
```

Inspect evaluates one sample per planned case. Its primary metric
`recorded_grade/confirmed_correct_of_planned` is the fraction of planned cases
confirmed correct. The separate metrics `recorded_grade/coverage` and
`recorded_grade/accuracy` report grading coverage and accuracy among scoreable
cases. Inspect also reports the numerators, denominators and observed statuses.
Undefined accuracy is omitted from the numeric metrics. Inspect logs contain
only sample ordinals, the pinned identities and scoring counts. Use the
portable verifier to reconcile the receipt against these metrics.

### EvalHub execution

EvalHub supports a read-only PVC through
`test_data_ref: {type: pre_recorded_data, pvc: {claim_name: <reviewed-input-pvc>}}`
and allows the recorded model identity as `model.name` without a serving URL.
The stock `inspect/custom` adapter selects an inference client before it loads
a standard task. The recorded provider invokes Inspect with no model and reports
the numeric results through EvalHub's adapter callbacks. [EvalHub API types](https://pkg.go.dev/github.com/eval-hub/eval-hub/pkg/api) ·
[Inspect adapter routing](https://raw.githubusercontent.com/eval-hub/eval-hub-contrib/main/adapters/inspect/_routing.py) ·
[Inspect no-model invocation](https://inspect.aisi.org.uk/models.html#no-model)

Render the tenant provider descriptor and the trusted code bundle using the
reviewed Inspect adapter image digest.

```sh
python3 integrations/evidence/evalhub/recorded_provider.py \
  --name "$PROVIDER_NAME" --image "$PINNED_INSPECT_IMAGE" --output /path/to/new-provider
```

An authorized operator registers the generated `provider.json` as a new
tenant-scoped provider. Stage its `trusted-provider.zip` alongside the two
reviewed JSON files at the root of the input PVC. The provider verifies the ZIP
against the SHA-256 in its registered entrypoint before extracting or executing
anything. Inspect reads the JSON inputs from fixed paths below `/test_data`.

Save the authenticated provider GET response for the UUID assigned by EvalHub
and compare it with the rendered provider. The verifier prints the SHA-256 to
put in the delivery worker's `providerSpecSha256` handoff field.

```sh
python3 integrations/evidence/evalhub/recorded_contract.py \
  /path/to/new-provider/provider.json provider-readback.json \
  --provider-id "$PROVIDER_ID" --tenant "$TENANT" --owner "$PROVIDER_OWNER"
```

The worker reads back the provider in the selected tenant before job creation
and when confirming a job, including recovery after a lost create response.
The approved pin covers the runtime entrypoint, image digest and benchmark,
and stays with the local request fence. Add the optional `jobOwner` handoff
field to require the same EvalHub resource owner on both create and readback.
A handoff without `jobOwner` matches the exact job configuration and pins in
the shared tenant.

EvalHub does not offer an atomic provider revision precondition on job
creation or readback. Restrict provider edits, use a fresh provider UUID for a
new definition, and verify the intended image and code ran in the controlled
adapter pod for the evaluation under review.

Use one benchmark with the following fields in an EvalHub evaluation job.
Set `parameters.num_examples` to the planned count from the portable verifier.

```yaml
model:
  name: <candidate-id>
benchmarks:
  - id: trollm-recorded-grade
    provider_id: <registered-provider-id>
    test_data_ref:
      type: pre_recorded_data
      pvc:
        claim_name: <reviewed-input-pvc>
    primary_score:
      metric: recorded_grade/confirmed_correct_of_planned
    parameters:
      num_examples: <planned-count>
      archive_sha256: <case-results-file-sha256>
      comparison_sha256: <comparison-file-sha256>
      candidate: <candidate-id>
      model_sha256: <recorded-model-sha256>
```

Save the completed job from an authenticated EvalHub API GET and reconcile
it against the same reviewed archive and comparison.

```sh
python3 integrations/evidence/evalhub/recorded.py /path/to/recorded-provider \
  --archive-sha256 "$ARCHIVE_SHA256" --comparison-sha256 "$COMPARISON_SHA256" \
  --candidate "$CANDIDATE" --model-sha256 "$MODEL_SHA256" \
  --job-result completed-job.json --job-id "$JOB_ID" --provider-id "$PROVIDER_ID" \
  --tenant "$TENANT" --dataset-pvc "$DATASET_PVC" --job-owner "$JOB_OWNER"
```

The `--job-owner` option checks the expected resource owner. Omit it if the
verification uses the shared tenant's job identity and exact configuration
pins. The reconciler checks the job and tenant, the benchmark and model selection,
the held label and source fingerprints, the sample count and every numeric
result. It also checks the adapter's zero-generation report and refuses content
or artifact exports. EvalHub may include the SDK's environment card with the
framework name and version. The reconciler prints the verified numeric summary
and the job identity.
