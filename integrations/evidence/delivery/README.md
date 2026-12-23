# Receive evidence and select downstream delivery

The receiver stores an immutable evidence archive by its byte SHA-256. It
accepts Android diagnostic exports, checked case results, supported Genie
profiles and numerical phase measurements. The phone's **Send** action uploads only the export
being reviewed. After acceptance, another explicit action can queue MLflow
metrics, a reviewed MLflow artifact, or a new EvalHub job. The operator names
the service and provides the credentials outside the flow and the export.

## Track a completed execution in MLflow

Use one MLflow run for each original flow execution to compare model calls, tool
calls, timing and coverage across devices or runtime versions. Start by preparing
the numerical file on the machine that holds the journals. For example, from the
repository root run

```sh
python3 integrations/evidence/execution_metrics.py \
  --archive examples/run-342/a04e/run-evidence.zip --output a04e-metrics.json
```

Review the file before sending it. It contains a fingerprint of the original run
identity, the main and supplied proxy journal checksums, the terminal outcome,
and numerical summaries. The original journals, tool arguments, results and
model content stay on the source machine. A separate checksum pins the flow
when the journal identifies it. An absent proxy is distinct from a supplied
empty journal. Each timing has a count of measured, missing and zero values.
MLflow shows a sum and range only for timings with an observation. A linked
mutation result records the executor's evidence about the call. Assess its
external effect using an independent observation.

In a Workbench with the MLflow client, configure an existing experiment using
`MLFLOW_TRACKING_URI`, `MLFLOW_TRACKING_TOKEN` and `TROLLM_MLFLOW_EXPERIMENT`.
Supply `MLFLOW_WORKSPACE` and the tracking server's CA when your installation
requires them. Choose a private, persistent state directory. This command
prints the tracking run ID after checking every metric's history.

```sh
python3 integrations/evidence/delivery/publish_execution.py a04e-metrics.json \
  --state-dir private-execution-state
```

For a hosted receiver, set `RECEIVER` to its HTTPS URL and
`TROLLM_EVIDENCE_RECEIVER_TOKEN_FILE` to its private token file. Store the
reviewed file, then select numerical MLflow delivery.

```sh
archive_sha256=$(python3 integrations/evidence/delivery/submit.py \
  --receiver "$RECEIVER" store --execution-metrics-only a04e-metrics.json)
python3 integrations/evidence/delivery/submit.py \
  --receiver "$RECEIVER" queue "$archive_sha256" mlflow
python3 integrations/evidence/delivery/submit.py \
  --receiver "$RECEIVER" status "$archive_sha256" mlflow
```

Coordinate writers to the experiment through one persistent state directory.
The receiver's worker uses its `state/` directory. Repeating a completed
receiver request returns its saved delivery status. To check MLflow again,
run the worker with `--once` or repeat the Workbench command with the same
file and state directory. Supplying different evidence for the same
execution, such as adding a previously omitted proxy journal, produces a
conflict. Keep both the execution lock file and its JSON state across restarts
and during recovery. They pin the archive and destination before a write.
Retain the original evidence when investigating a conflict or a delivery
awaiting confirmation. Independent writers using
different directories can race during the first import.

## Prepare and transfer a local case-results archive

Keep the independent labels and original outcome JSONL. The preparer checks
the canonical pack digest, trial identities, provenance and repeated records.
It writes a bounded `trollm.case-results.v1` file and prints the hash of the exact
bytes to store.

```sh
python3 integrations/evidence/delivery/case_results.py \
  integrations/evidence/examples/cases.json integrations/evidence/examples/observations.jsonl \
  --output /tmp/reviewed-case-results.json
```

Choose a dedicated receiver and configure `TROLLM_EVIDENCE_RECEIVER_TOKEN_FILE`
with a private token file. The command prints the verified archive digest.
A second command selects a distinct delivery and returns after it is queued.
For a private CA, pass `--ca-file` before either command.

```sh
python3 integrations/evidence/delivery/submit.py --receiver https://receiver.example.invalid \
  store /tmp/reviewed-case-results.json
python3 integrations/evidence/delivery/submit.py --receiver https://receiver.example.invalid \
  queue "$archive_sha256" mlflow
```

The default MLflow projection includes numerical diagnostic timings, case
attempts and provenance hashes. A checked case-results archive includes
exact-text scores and labelled-case denominators. The MLflow worker uses
stable metric and trial keys to read back the supported projection. The
explicit `queue "$archive_sha256" mlflow --include-reviewed-content` option
accepts a complete reviewed Android content export and requests an artifact
readback by exact digest. Keep references and trace responses inside the
private archive unless that separate artifact action is authorized.

A workstation can also prepare a numerical archive from an Android system trace and its matching checkpoint. Use the same `store`, `queue` and `status` commands with the MLflow destination. The phase archive carries the source fingerprints, selected measurements and coverage. [Export phase measurements](../ANDROID-PERFETTO.md#share-selected-phase-measurements-with-mlflow)

For an imported frozen-call session, run `frozen.py score --session-metrics`
with the reviewed handoff and its returned report. Each file in the output
directory describes one session. Store the selected file with
`--session-metrics-only`, then queue its digest for `mlflow`. The tracking
run includes per-case token counts and timings, model verification and load
times, available worker-level hardware measurements, and coverage for missing
or unsupported cases. Case, hardware and model identities are fingerprints.
The receiver permits numerical MLflow delivery for this format.
[Prepare numerical session measurements](../replay/README.md#run-saved-calls-on-a-diagnostic-phone)

The `evalhub` target starts a new job using an operator-staged dataset and a configured
model service. It accepts a reviewed pack SHA and an exact model pin shared
by the selected evidence and one allowlist entry. The adapter receives cases
from its staged read-only PVC. A completed phone response or MLflow record
does not become a new prompt. Use the [EvalHub task guide](../evalhub/README.md)
for staging files and retrieving the job result.

Use `evalhub-recorded` to grade answers from an earlier frozen session.
Stage the reviewed `case-results.json` and `comparison.json` beside the
verified provider code bundle on the provider's read-only data volume.
The case-results file contains the queries, reference labels and shared
responses or normalized tool decisions. The comparison contains the device
profile, case identities, timings and coverage. Review both files before
placing them in an evaluation project. Then store the case-results file and
explicitly queue its digest for the recorded target.

```sh
python3 integrations/evidence/delivery/submit.py --receiver "$RECEIVER" store reviewed/case-results.json
python3 integrations/evidence/delivery/submit.py --receiver "$RECEIVER" queue "$archive_sha256" evalhub-recorded
python3 integrations/evidence/delivery/submit.py --receiver "$RECEIVER" status "$archive_sha256" evalhub-recorded
```

The operator enables `evalhub-recorded` in `TROLLM_DELIVERY_TARGETS` and
sets `TROLLM_EVALHUB_RECORDED_HANDOFFS` to a reviewed JSON allowlist. Its
`format` is `trollm.evalhub-recorded-handoffs.v1`. Each object in `entries`
binds one exact `archiveSha256` to `comparisonSha256`, `casePackSha256`,
`candidate`, `modelSha256`, `caseCount`, `providerId`, `providerSpecSha256`
and `datasetPvc`. Set `jobOwner` to the expected EvalHub resource owner when
a specific worker identity must create or recover the job. For example,
`system:serviceaccount:example-tenant:evaluator` identifies a service account.
Without this field, ownership matching uses the exact request configuration
and pins in the shared tenant. The delivery identity needs permission to read
the provider and submit jobs in `TROLLM_EVALHUB_TENANT`, using the configured EvalHub URL,
bearer and trusted CA. The model name identifies the producer of the recorded
answers. Grading reads them on the cluster, with no model endpoint or model
authentication. Live and recorded deliveries have independent request history.
A completed submission supplies the EvalHub job ID. Retrieve its terminal
result and check the metric values against the reviewed files.
[Register the provider, stage the dataset and check a grade](../evalhub/README.md)

## Send a complete diagnostic archive to MLflow

Save the reviewed worker ZIP from the diagnostic app and unpack it into a new private directory. In a workstation or workbench with the MLflow client, set the same tracking URI, experiment, workspace, trusted CA and scoped token as the operations below. Select an existing MLflow run in that experiment. Check the manifest digest and review the retained content before sharing all its files.

```sh
python3 scripts/android/unpack_diagnostic_archive.py worker.zip --output private-worker
sha256sum private-worker/manifest.json
python3 integrations/evidence/delivery/segment_mlflow.py private-worker/manifest.json \
  --manifest-sha256 "$reviewed_manifest_sha256" --mlflow-run "$existing_run_id" \
  --state private-delivery-state --share-reviewed-files
```

Open `trollm-diagnostics/<manifest-sha256>/` in the run’s **Artifacts** tab. The importer checks each uploaded file against the reviewed bytes and publishes the manifest last. Keep the local state when retrying. A lost acknowledgement requires matching readback before another write. The tracking service must expose its authenticated, same-origin MLflow artifact proxy. For EvalHub, select and label the task cases you want to evaluate.

## Run the optional worker

Run `python3 integrations/evidence/delivery/worker.py --root /path/to/receiver`
with the same restricted filesystem identity as the receiver. After queuing, run
`submit.py --receiver https://receiver.example.invalid status "$archive_sha256" mlflow`
to read the authenticated delivery status. Use `--include-reviewed-content` to
select the separately authorized artifact delivery. A completed EvalHub delivery
provides the job ID; its evaluation outcome is retrieved from EvalHub. Add `--once`
for one pass. Enable only the configured integrations. The worker reads
immutable archives and queue records, and writes durable state in `state/`.
Use its sanitized state to distinguish incomplete, fenced and completed
deliveries. For EvalHub, completed delivery means the API created the job and
returned its identity on readback. Job completion is available from the
EvalHub API.

The worker logs the operation and numeric HTTP status for unexpected EvalHub
responses. Use this command on the receiver host to read retained observations.

```sh
python3 integrations/evidence/delivery/worker.py --root /path/to/receiver \
  --evalhub-http-evidence "$archive_sha256"
```

The command reads local state without connecting to EvalHub. The result includes
the intent and prepared request fingerprints and a `historicalHttpFailures`
object such as `{"create":422,"lookup":429}`. It retains the first observed
create status and the latest observed status for each `lookup` or `readback`.
These observations can outlast the attempt that produced them, including a
preflight error or a later successful reconciliation. Consult the authenticated
`status` command for the current delivery state and reason code.

An empty object means the optional `state/<sha256>.evalhub.http-evidence`
receipt is absent. A corrupt, unreadable, or mismatched receipt produces a
sanitized error and a nonzero exit status.

- MLflow uses `MLFLOW_TRACKING_URI`, `MLFLOW_TRACKING_TOKEN` and
  `TROLLM_MLFLOW_EXPERIMENT` for an existing named experiment.
  Set `MLFLOW_WORKSPACE` when required and
  `MLFLOW_TRACKING_SERVER_CERT_PATH` for a private CA. The operator's
  MLflow identity must have experiment read and metric publish permissions.
  The worker disables the SDK's separate anonymous usage reporting before
  loading MLflow. Experiment metrics and tags go to the configured tracking
  server. The worker waits for each metric batch and reviewed-artifact tag
  write to finish before checking the stored values, including when it
  resumes a delivery to an existing finished run. [MLflow usage reporting](https://mlflow.org/docs/latest/community/usage-tracking/)
  Reviewed artifacts stream through a fixed path on the selected HTTPS
  tracking origin. Use `TROLLM_MLFLOW_ARTIFACT_ROOT` to limit its path
  further. The worker disables multipart transfers and rejects redirects
  for reviewed artifact writes and readback. A backend must support its
  direct tracking-proxy byte stream.
- A live EvalHub evaluation uses `TROLLM_EVALHUB_URL`, `TROLLM_EVALHUB_TOKEN` and
  `TROLLM_EVALHUB_HANDOFFS`. Set `TROLLM_EVALHUB_TENANT` and
  `TROLLM_EVALHUB_CA_FILE` when required. The model Secret belongs to the
  EvalHub tenant and uses the service's model authentication fields.
  [EvalHub API](https://eval-hub.github.io/eval-hub/)
- `TROLLM_DELIVERY_TARGETS` optionally checks that only those comma-separated
  integrations start. Helm populates this list from `receiver.delivery.targets`.

The live evaluation handoffs file names the reviewed staging identities. Use one entry per
case-pack/model pair. The model digest refers to the exact bytes at the
configured serving endpoint. Stage the matching task code and actual case
pack on the named PVC using the task guide.

```json
{
  "format": "trollm.evalhub-handoffs.v1",
  "entries": [{
    "casePackSha256": "<canonical-case-pack-sha256>",
    "modelSha256": "<served-model-sha256>",
    "modelUrl": "https://model.example.invalid/v1",
    "modelAlias": "served-model",
    "secretRef": "model-auth",
    "datasetPvc": "reviewed-case-dataset",
    "caseCount": 8,
    "timeoutSeconds": 360
  }]
}
```

To override the Inspect request, put the reviewed [request profile](../evalhub/README.md#pin-the-serving-request) in the entry as `requestProfile` and its canonical UTF-8 JSON SHA-256 as `requestProfileSha256`. The worker requires both values together. It sends the canonical string and fingerprint as task arguments and checks their exact readback before accepting delivery. The staged benchmark timeout stays separate. An evidence receipt cannot change the operator profile or enable raw adapter logs.

On a lost create response, the worker reconciles only a positively identified
remote run or job with the same delivery identity. A fenced record with no
matching remote identity requires operator reconciliation. An HTTP status
records only the observed response and leaves the fence in effect. After a possible
artifact write, the worker waits for digest-matching readback from the
tracking service. The blocked state identifies an inapplicable retained
archive. The error state identifies an unavailable target before a remote
write. Keep the state file
with the evidence and intent; removing it can permit a duplicate remote
operation. Regular replay of completed local intents is read-only.

For a managed installation supply a pinned worker image to the optional
[receiver sidecar](../../../deploy/helm/trollm/README.md). The
[Containerfile](Containerfile) pins a Linux/amd64 Alpine CPython 3.12 base,
signed Alpine security updates by package checksum, and the exact
[42-wheel musllinux lock](requirements-musllinux-amd64.txt). The worker
uses [mlflow-skinny 3.19.0](https://pypi.org/project/mlflow-skinny/3.19.0/)
with its multipart dependency. Updating the worker leaves the tracking
server and its database unchanged.

Use the scoped CI build context or prepare those same files locally. The
container installs wheels with mandatory SHA-256 matching and verifies
their installed dependencies. In environments with a corporate proxy,
provide a CA bundle in the builder and supply its build-time path as
`PIP_CERT`. Kaniko uses its existing trust directory. The mount, build
arg and proxy configuration stay outside the final image. Run the image as
non-root and scan the resulting archive for HIGH/CRITICAL vulnerabilities
and embedded secrets before selecting its digest in Helm.

The runtime uses TLS plus operator-configured trust roots. Delivery targets
and their credentials come from the operator's environment.
