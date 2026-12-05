# Compare verified requests on a Linux host

The replay runner takes captured application requests, the original installable
flow archive and a separate case pack with reviewed answers. Requests can
come from a main journal and its opted-in model-call capture or from reviewed
Android worker archives. It checks each request against the receipt for that
event. The reasoner runner accepts tool-free tasks. For a coder's tool, route
or prose decision, use the [coder runner](#offline-coder-decisions). In either
case the original prompt must equal the labelled query byte for byte. The original response
and reference answer stay with the local verifier and scorer. The probes receive
the captured application request and configured sampling options.

Select one distinct event per case in a JSON file with format
`trollm.replay-requests.v1`. Its `cases` array contains objects such as
`{"caseId":"charger-port","eventSeq":4}`. The sequence points to a
`model_call` record in that run's main journal. The driver checks the
flow archive and its internal manifest pins and compares the loaded plan
digests to the journal. The operator supplies the expected archive SHA-256 and
must retain the trusted relationship between the archive, journal and capture.
The proof marks that association as operator-supplied, with journal-verified
plan digests. The registry digest comes from the supplied archive. Request
receipts verify the captured content against the journal.

## Run a comparison

Use local, reviewed files and build with the intended source revision and CPU
configuration. The Python driver uses the repository's
[Python requirements](../../../scripts/requirements.txt) and requires Linux
procfs access. The local executable supplied for each candidate is trusted
program code. The ordinary llama.cpp probe can be shared across two compatible
models.

```sh
cargo build --locked -p trollm-models --features llama --example evidence_replay_probe
probe=target/debug/examples/evidence_replay_probe

python3 integrations/evidence/replay/compare.py \
  --pack /private/cases.json --requests /private/requests.json \
  --journal /private/run/events.jsonl --capture /private/capture.json \
  --flow /private/flow.tar --flow-sha256 "$flow_sha" \
  --candidate baseline /local/baseline.gguf "$baseline_sha" "$probe" "$revision" \
  --candidate candidate /local/candidate.gguf "$candidate_sha" "$probe" "$revision" \
  --output /private/new-replay

python3 integrations/evidence/protocol.py /private/new-replay/observations.jsonl \
  --pack /private/cases.json --compare baseline candidate
```

Use the revision attributable to each compiled probe. The driver fingerprints
each executable and its requested settings in the evidence. It opens the
model and executable once, verifies the model pin, checks file identity
between trials, and rechecks both hashes at the end. Each child uses the
verified model file via an inherited descriptor. The ordinary adapter
renders with the GGUF chat template or its model-specific fallback. The
optional BitNet pilot uses the built-in `BITNET_CHAT_TEMPLATE` pinned by
its adapter source revision, alongside the GGUF vocabulary. The Python driver
passes the captured grammar, ordered stop list and token/time bounds exactly.

Runs use one model process per trial and alternate which candidate goes first
across cases and repeat numbers. State `cold` describes a newly loaded model
process. The operating system's file cache may already contain its pages.
The watchdog includes startup, load and teardown and is separate from the
captured cooperative generation timeout. It bounds the trusted direct native
probe process. The runner checks the destination filesystem before model loading.
It stages all records in a private sibling directory, reserves a fresh destination
name and publishes the complete batch by renaming it into place. An interruption
between reservation and publication can leave an empty directory. A finished
batch contains both `proof.json` and `observations.jsonl`. Use a new output directory and `--repeat` for another trial of
the same configuration.

`observations.jsonl` contains neutral semantic and host-fitness rows.
The exact-text rubric scores text returned with a normal stop. Timeouts
and other finishes or process failures count in the denominator.
`proof.json` includes the original request/capture/flow fingerprints and
event numbers, finish classes, wall times, response digests, comparison and
candidate pins. The per-trial adapter call and first sampled token durations
use the native boundaries. Peak resident memory, when present, is the Linux
process high-water mark sampled after load or generation. The first sampled
token measurement overlaps other duration phases.

Model verification by the driver is measured once per candidate. A probe’s
additional verification, when reported, has a separate per-trial measurement.

The proof pins the exact `observations.jsonl` bytes from this batch. The [paired measurement report](../README.md#compare-measured-performance-on-the-same-cases) can summarize this batch or several distinct repeats.

The owner-only output directory contains the complete replies from calls that stopped normally. `--retain-partial` also saves any
returned text from other finishes in the private `partial-replies.jsonl`.
Review the retained content before sharing it. Each native probe calls the ordinary `ModelSlot` boundary directly. Measure whole-flow behavior and physical-phone fitness in their respective environments.

## Compare both weights with an appended prompt suffix

The driver runs both candidates under one prompt condition per invocation. For
an authoring comparison, retain the original run and use a new output directory
for the suffix run. Use the same reviewed pack, original capture, candidates and
sampling settings for both invocations.

Add `--prompt-suffix /private/suffix.txt --prompt-suffix-sha256 "$suffix_sha"`
to the replay command. Supply the SHA-256 of the exact nonempty UTF-8 file.
The driver first verifies the original case pack and application requests.
It then appends the file contents to each prompt, preserving all whitespace,
line endings, labels, request limits and stops. The probe applies its chat
template to the derived user prompt. Pin any newline separator in the file.

The private batch contains a `derived-case-pack.json` alongside the observations
and proof. Use that pack with the neutral scorer or offline provider projections.
The observations identify this derived pack and the suffix replay. The
`trollm.host-prompt-variant.v1` proof identifies the original case pack, source
lineage, suffix and both request fingerprints for each case. Exact-original
paired fitness reports require the ordinary replay proof format.

```sh
python3 integrations/evidence/protocol.py /private/new-variant/observations.jsonl \
  --pack /private/new-variant/derived-case-pack.json --compare baseline candidate
```

## Offline coder decisions

`coder.py` compares what two candidates would choose on a captured model
request. Supply the reviewed source events, their original installable bundle
and independent labels. Each case contains its `id`, the exact application
prompt in `query`, and a `label`. The model receives the original prompt,
grammar and generation limits. Reference answers stay with the scorer.
[Coder label schema](../../../schemas/coder-replay-cases.v1.schema.json)

| Authored task | What the scorer compares |
| --- | --- |
| Tool-free `model-prose` | The trimmed reply against a prose label such as `{"kind":"prose","text":"expected text"}`. |
| `tool-result` with `local.calculate` | The chosen tool and its model-owned arguments, for example `{"kind":"tool","server":"local","tool":"calculate","args":{"operation":"subtract","left":"12.50","right":"2.25"}}`. The decimal strings are compared exactly. |
| `flow-route` with `flow.choose` alone | The authored exit name, for example `{"kind":"route","route":"clarify"}`. |
| `tool-or-route` with `local.calculate` and `flow.choose` | One calculator decision or one of the node's authored exits. Missing information can have its own reviewed route label. |

For a routed task, the classifier checks the captured grammar against the
node's route names and the task's ordered grants before running either
candidate. It uses the executor's fence parser and the built-in calculator
schema. Calculator cases require all three arguments to be model-owned.
Tasks with bound calculator inputs, other tools or mutations need separate
replay support.

A route score concerns the label in the reply. A whole-flow check uses the
original executor's transition, terminal state and any independent
postcondition. For example, a top-level decision flow can send different
labels to different end nodes with `outcome: succeeded`. Replaying one
model decision uses a classifier with no tool gateway or graph executor.
[Authored route semantics](../../../docs/ADAPTIVE-FLOWS.md)

Use the repository's pinned native model probe and classifier executables
from a trusted local checkout. The classifier builds without model
libraries.

```sh
cargo build --locked -p trollm-core --example coder_replay_reply
python3 integrations/evidence/replay/coder.py \
  --pack /private/coder-cases.json --requests /private/selection.json \
  --journal /private/events.jsonl --capture /private/capture.json \
  --flow /private/original.tar --flow-sha256 "$FLOW_SHA256" \
  --classifier target/debug/examples/coder_replay_reply \
  --classifier-sha256 "$CLASSIFIER_SHA256" \
  --candidate ordinary /private/ordinary.gguf "$ORDINARY_SHA" /private/native-probe "$REVISION" llamaCpp \
  --candidate alternate /private/alternate.gguf "$ALTERNATE_SHA" /private/native-probe "$REVISION" llamaCpp \
  --output /private/coder-comparison
```

The report retains exact prompt, grammar, stop strings and generation
bounds in a private frozen-request file. Raw replies and normalized
outcomes use separate files. Malformed fences or arguments, timeouts
and generation errors have distinct outcomes. A BitNet candidate skips
grammar-bearing cases and reports them as unsupported. No recorded tool
choice is dispatched by replay. Tool results and external effects
require a separate live or scripted workflow check.

The [paired pilot receipt](examples/coder-pilot.json) uses two requests from
the same synthetic graph and two real ordinary host probes. Both models
returned the expected literal prose. The v342 Qwen coder also selected
the exact calculator arguments. The converted SmolLM2 F16 candidate finished
generation with a calculator reply that failed the input schema. The pair
checks the scoring path on two authored cases. The source run used a
scripted model, and its own replies stayed separate from the labels.


## Compare flow revisions with fixed weights

Use saved calls to inspect an original decision. Preserve the original request
and its evidence links when comparing a revised prompt. A changed binding or
authored step needs a full run to check the new inputs and tool effects. Run
both bundles through the normal Linux executor with the same pinned weights,
sampling, bounded CPU, memory and deadline. Freeze representative held-out
cases and independent labels before the comparison. Record omitted and failed
cases, correct abstention, tool outcomes, verified final results, tokens and
wall time. The selected full flow goes through ordinary setup, Start and
recovery on the physical handset. [Flow authoring](../../../docs/FLOW-AUTHORING.md) · [Handset qualification](../../../docs/DIAGNOSTIC-AND-HOSTED.md)

## Replay one captured call on Android

With content capture enabled for a run, the app can replay an eligible saved
model call from that run's evidence. The request, including any grammar, stop
strings and generation bounds, comes from the original capture and must match
the retained event, installation and model. The app uses the original local
model settings and replay seed `0` for fresh inference. Replay dispatches zero
tools. Exact replay preparation requires complete, unredacted content, the
original journal and the installed model file.

The saved result includes timing, source fingerprints and whether the original
reply was available. A recorded failure with a complete request can be replayed.
This local replay has no independent label, so its export carries `capturedSource` and a null
`casePackSha256`. For scored evaluation, prepare a reviewed pack with
independent labels.

## Run saved calls on a diagnostic phone

Use this workflow to ask a second model what it would have done at the same
point in an earlier run. It also measures the local model on the device.
The workstation verifies the original request, tool grammar and limits.
The phone feeds them directly to its model. A returned tool call or route
choice stays in the reply. The independent answers stay with the evaluator.

Prepare one file per candidate using the original flow bundle and a reviewed
worker selection. `model.json` is the local [candidate model descriptor](../README.md#send-a-tested-candidate-to-the-diagnostic-phone).
The optional `--weights` argument verifies a local copy of the GGUF during
preparation. For coder decisions, use the native classifier built from this
source. For exact-text reasoner cases omit both classifier options.

```sh
cargo build --locked -p trollm-core --example coder_replay_reply
CLASSIFIER=target/debug/examples/coder_replay_reply
CLASSIFIER_SHA=$(sha256sum "$CLASSIFIER" | cut -d' ' -f1)
python3 integrations/evidence/replay/frozen.py prepare \
  --pack coder-cases.json --worker-sources selected-workers.json \
  --flow original-flow.tar --flow-sha256 "$BUNDLE_SHA256" \
  --model model.json --seed 42 \
  --classifier "$CLASSIFIER" --classifier-sha256 "$CLASSIFIER_SHA" \
  --output model-calls.json
```

Keep the printed `packSha256` with the original selection. To verify the
file again, rerun the preparation command with `--check model-calls.json`
in place of `--output`. A single original journal and capture, or a single
segmented worker, can use the same source options as the host runner.
The file contains the exact selected prompts and may contain sensitive text.

1. Copy the workstation's `model-calls.json` to **Downloads** on the
   phone. On the matching verified model's **Setup details**, tap **Run
   prompts from a file…**, then **Choose file**.
2. Review the model, settings and number of prompts. **Measurements only**
   keeps timings and reply fingerprints. Choose **Measurements and new
   replies** when you need the output text as well. Tap **Run saved
   prompt** or **Run saved prompts**.
3. Under **Manage flows → Prompt reruns**, choose the finished session.
   Review what to include and save the file. An interruption retains
   completed results. Starting again creates a separate session.

The file can hold 1–16 calls in 1 MiB. Each generation has its original
positive time limit and at most 2,048 output tokens. The combined generation
allowances can cover ten minutes. Verification and loading have a separate
timer. A native operation already in progress can run past a cooperative
deadline. The session verifies the selected model once and keeps the loaded
weights between calls. The app reports which calls reused the model.
Ordered stop strings and fractional-second limits keep their original values.
BitNet reports its grammar-bearing cases as unsupported. The local store
holds up to twelve sessions. Its 4 MiB export records when an opted-in reply
exceeds the 24 KiB text allowance. [Input format](../../../schemas/frozen-calls.v1.schema.json) · [Export format](../../../schemas/frozen-call-results.v1.schema.json)

Back on Linux, check an export against the original labels and the trusted
file digest. Supply a second `--run` with a distinct name to compare two
sessions. Both must trace to the same original requests.

```sh
python3 integrations/evidence/replay/frozen.py score --pack coder-cases.json \
  --classifier "$CLASSIFIER" --classifier-sha256 "$CLASSIFIER_SHA" \
  --run baseline baseline-calls.json "$BASELINE_SHA256" baseline-result.json \
  --run candidate candidate-calls.json "$CANDIDATE_SHA256" candidate-result.json \
  --output comparison.json
```

Read correct decisions, wrong decisions, failed calls and unscored cases
together. The percentage among scored cases includes failed calls. The
percentage confirmed correct out of all planned cases also retains the
unscored cases in its denominator.
Exact-text reasoner labels can be checked against reply length and SHA-256.
A coder's choice requires its actual reply for native parsing. Interrupted
and unsupported cases retain their place in the planned count. The timing
comparison selects correct stopped answers with equal input and output token
counts, comparable native settings, the same build and matching model-reuse
conditions. Use `--vary device` when the model and settings are held fixed
across two boards. Record which physical units and firmware the operator used.

For a chip investigation, retain the matching Android system trace and
receipts export. The analyzer can join prefill and generation to individual
cases and the one-time model load to its session. It reports measured CPU
time and available rail energy with their coverage. [Match a frozen-call session to Perfetto](../ANDROID-PERFETTO.md#match-a-frozen-call-session-offline)

### Export numerical session measurements

Use `--session-metrics NEW_DIRECTORY` in place of `--output` to share only
the numerical projection. Select one or two `--run` entries and use the
same pinned input and classifier arguments as for scoring. The new private
directory contains `session-1.json` and, for a pair, `session-2.json` in the
order supplied. The scorer prints each file's SHA-256 under `sessionMetrics`.
Review the exact file before delivery. Each file is one session and becomes
one MLflow run. [Receiver and provider delivery](../delivery/README.md)

The archive gives the platform, engine, terminal state, hashed session ID
and report, pack, model, settings, build and device-profile pins. Each case uses its original
ordinal, a hash of its case ID, and the source and request fingerprints from
the frozen pack. A case also pins the native execution settings when
recorded, including the backend only when reported. These fingerprints
support matching against the operator's verified originals. Keep them within the intended audience because someone
with a candidate input can check it against a fingerprint. The archive has
no prompts, replies, labels, raw identities, device names or firmware strings.
[Portable schema](../../../schemas/frozen-session-metrics.v1.schema.json)

Case metrics include measured executor call, preparation inside the call,
prefill, generation and time to first sampled token in milliseconds, plus
input and output token counts. First-token time can overlap the phases.
Outcome and assessment are separate. For example, a stopped coder call with
withheld text has timings and unknown correctness. Unsupported calls, pending
submissions and missing cases each retain their ordinal without inferred
measurements. Native failures record available timings and token totals when
reported. Zero is recorded when measured. Missing metrics mean unavailable.
One-time weight verification and model load are worker metrics. The first
confirmed call is marked fresh and later calls are marked reused.

Android worker observations include retained and omitted sample counts,
sample windows, process CPU time over its observed window, process and system
memory, thermal status and dimensionless thermal headroom, and whole-battery
readings where available. CPU reflects the app process over its observation
window. Battery temperature uses tenths of a degree Celsius, voltage uses
millivolts, and current uses signed microamperes. The whole-battery charge
counter uses microampere-hours and the remaining energy counter uses
nanowatt-hours. Counter endpoints retain their observation offsets. Charging
and plugged endpoints are 0 or 1, with the native observation count where
recorded. These readings cover the whole battery. The archive supplies no
battery energy delta or per-call power estimate. Publication refuses integers
outside MLflow's safe integer range. Linux replay has no Android sampling.
Keep independently verified Perfetto evidence for trace-based CPU scheduling
or rail-energy measurements.

### Stage recorded case data for provider evaluation

To stage a content-bearing provider handoff, replace `--output` with
`--recorded-provider NEW_DIRECTORY`. This creates `comparison.json` and
`case-results.json` together and prints both file digests under
`recordedProvider`. The comparison also records the case-results digest.
`--case-results reviewed-results.json` still writes a stand-alone case
results file if the provider only requires that file. These case results
include reviewed queries, labels, measured case data and selected normalized
decisions. Review them for the intended provider. Preparation and scoring work
offline. [Receiver and provider delivery](../delivery/README.md)

## Replay a saved Android content checkpoint

For an ordinary flow, choose **Save extra run details → Measurements and
text** before Start. When it finishes, open **Saved run data → Export run
data…**, select **Measurements and text**, preview and save the file. Take
that JSON to the workstation.
It can contain private prompts and replies. Review the file locally and record
its SHA-256. A receipts-only file is sufficient for hardware measurements.
Exact model replay also needs the original application request.

Keep the installed flow's original bundle, a reviewed case pack and the
`trollm.replay-requests.v1` selection for this worker. Each selected case's
query must equal the captured prompt. Choose the reference answer independently.
For a tool-free reasoner case, run this command from the repository root.

```sh
python3 integrations/evidence/replay/frozen.py prepare \
  --checkpoint worker-content.json --checkpoint-sha256 "$CHECKPOINT_SHA" \
  --flow original-flow.tar --flow-sha256 "$FLOW_SHA" \
  --pack cases.json --requests selected-events.json --model model.json \
  --output model-calls.json
```

`CHECKPOINT_SHA` and `FLOW_SHA` are the hashes of the exact files reviewed.
The command verifies the installation manifest against the phone's recorded
installation, checks the selected main event and numerical receipt, and retains
the model's original prompt, grammar, ordered stop strings and effective
generation limits. The prepared file contains the selected prompts. Use
`--check model-calls.json` in place of `--output` to reconstruct and verify it
before transfer. Coder cases also require the pinned classifier described
above. On a workstation, the same checkpoint and selection arguments work with
`compare.py` and `coder.py` for two local models.

Each selected call is identified within the reviewed checkpoint. Its source
outcome and the candidate's new result are separate observations. A call that
timed out or reached its token limit can still supply a verified input. Report
the available worker interval and omissions alongside results. Redacted or
missing request text cannot establish an exact replay. This input requires the
checkpoint's original model capture to pass its unredacted-content checksum.
Identical prompts can have different effective time limits when earlier work
used different amounts of the flow budget. Compare the recorded limits and
output token counts before attributing a timing difference to a model or device.

## Replay reviewed Android segments

Use the stopped worker's reviewed `manifest.json` and JSONL parts in the same
private directory. Record the exact manifest SHA-256 when reviewing the source.
The manifest pins each part. The replay runner verifies the selected model
call against the archived main event and numerical receipt, then checks its
frame, slot and task against the exact installed flow bundle. Supply the
original archive with its whole-tar `--flow-sha256`; the worker's installation
pin identifies the manifest bytes inside that tar.

Use `--segments /private/worker/manifest.json --segments-sha256 "$MANIFEST_SHA"`
in place of `--journal` and `--capture`, and keep the reviewed `--requests`
mapping and independent case pack. Each selected case must match the archived
request and a successfully finished, unredacted call. A case whose evidence
was omitted, redacted, failed or missing needs a different source. The recorded
model SHA is carried as provenance. The local candidate model pins still
identify the independently selected probes. The reasoner admits tool-free
prose. The coder uses its own tool, route and prose contracts. A verified
root setup can pin a model. Any setup-level calculator argument rule
makes that tool call ineligible.

The report identifies a scoped Android worker projection. Each stream records
its starting and ending consent watermarks, actual quota, retained records
and capture omissions. Main and proxy coverage report any unknown sequence
gaps separately. Earlier or later workers' records and missing ranges are
outside that source. Optional original-journal verification compares the
full decoded event when it is unredacted, and protected identity fields
plus the source hash for redacted projections. Those fingerprint-only
projections remain ineligible for exact replay. Use the original-journal
path when starting from a complete native main journal and capture.

### Use original requests from several Android runs

Put each private worker manifest beside its exported parts. Create a [worker
selection file](../../../schemas/worker-request-selection.v1.schema.json)
that assigns each labelled case to one original call. Sequence numbers belong
to individual runs. Two different runs can both contribute event 4.

```json
{
  "format": "trollm.worker-request-selection.v1",
  "casePackSha256": "<digest of the label pack for the chosen runner>",
  "workers": [
    {"manifest": "run-a/manifest.json", "manifestSha256": "<reviewed manifest SHA-256>",
     "cases": [{"caseId": "charger-port", "eventSeq": 4}]},
    {"manifest": "run-b/manifest.json", "manifestSha256": "<reviewed manifest SHA-256>",
     "cases": [{"caseId": "replacement-cable", "eventSeq": 4}]}
  ]
}
```

Run either comparison with `--worker-sources selected-workers.json` in
place of `--requests`, `--journal` and `--capture`. Keep the original
`--flow` and `--flow-sha256`. Relative paths start at the selection file.
All workers must come from the same installation. Each selected case needs
a complete, unredacted request from a task supported by the chosen runner.
Its prompt must match the case query exactly. This selection accepts up to
32 cases. Each case retains its own worker-manifest, event and request
fingerprints, even when two workers use the same event sequence number.

For the reasoner, `casePackSha256` identifies the canonical JSON of its
`trollm.case-pack.v1`. For the coder, it identifies the exact bytes of the
`trollm.coder-replay-cases.v1` labels file. Use `sha256sum coder-cases.json`
on the actual file, including its final newline if present. To run another
trial, pass a positive `--repeat` identifier and use a fresh output directory.
Each invocation runs both candidates once per eligible case.

The original call may have hit its token limit or failed after its request
was captured. The proof retains the original finish, failure flag and any
response fingerprint. Only the request is sent to the candidate. The score
uses the independently reviewed answer for that case.

For workers originally collected against a different labelled pack, record
its exact `sourceCasePackSha256` on the worker and use `sourceCaseId` on a
case whose original ID differs. Ordinary untagged flow runs need only the
manifest pin, case ID and event sequence. Retain the selection file and
its archives to recheck the original evidence.

For a dataset handoff, give the local builder the approved manifests beside
their parts. The command and split names are retained for compatibility.

```sh
python3 integrations/training/build_dataset.py --draft-from-android \
  --train /private/review-worker/manifest.json \
  --test /private/held-out-worker/manifest.json \
  --output /private/dataset-approval.json
```

Review the selected call sequences, assign independent labels and group related
scenarios. Record permission for dataset preparation in the approval. Authorize
external sharing separately. Keep all checkpoints for a run in one split and
keep related scenarios together. Use
`--approval` to write the JSONL splits and manifest after review and
`--review-receipt` to record the inclusion and exclusion decisions. The builder
rechecks source integrity and includes request, worker and model fingerprints
for eligible tool-free reasoner prompts. Reopen the exported files and compare
their digests and counts to the manifest before handing them off. [Dataset preparation](../../training/README.md)
