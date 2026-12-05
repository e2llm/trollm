# Evaluate the synthetic purchasing cases with Foundry or ODH MLflow

Run these commands from the repository root. The standard-library projections read the same case pack and validated observations. Both keep the independent reference, candidate, case, trial, repeat, source kind, and original observation digest. Candidate summaries count errors and timeouts in the attempted denominator. `trial_coverage` also counts trials represented only on the execution-integrity or device-fitness axis. The exported rows contain semantic evidence. The operator selects and reviews the inputs before sharing any content. Digests can reveal equality between exports.

Each projection is limited to 32 MiB of formatted UTF-8, including repeated case text on each trial. The command checks the full output size before writing. The two optional acceptance checks below read small JSON documents of up to 64 KiB.

```sh
pack=integrations/evidence/examples/cases.json
observations=integrations/evidence/examples/observations.jsonl
python3 integrations/evidence/providers.py foundry "$pack" "$observations" > /tmp/trollm-foundry.json
python3 integrations/evidence/providers.py mlflow "$pack" "$observations" > /tmp/trollm-mlflow.json
```

## Foundry dataset requests

`create_evaluation` defines a `string_check` grader comparing the recorded response with the independent reference using exact equality. `create_run` includes the answered items as inline JSONL records. The accompanying local `coverage` lists all attempted trials. When every trial lacks an answer, `create_run` is null. A model or agent target would generate new answers. The two request bodies here use precomputed answers. [Foundry dataset evaluations](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation-datasets) · [Official grader sample](https://github.com/Azure/azure-sdk-for-python/blob/main/sdk/ai/azure-ai-projects/samples/evaluations/sample_evaluations_graders.py)

The optional checker regenerates the entire projection from the bundled pack and observations. For another selected input use `--pack` and `--evidence`. It checks the official OpenAI Python Evals client that Foundry's projects SDK exposes, using Pydantic v2 and HTTPX. It checks the parameter types and the serialized methods, paths and bodies against an in-memory transport using a placeholder credential. The transport returns a deliberate local error after recording each request. The answer count comes from the serialized items. This check produces no hosted evaluation scores.

```sh
python3 integrations/evidence/providers/foundry_check.py /tmp/trollm-foundry.json
```

For an approved cloud run, use the project client to create the evaluation and start the run. The managed job can be polled for its item results. For a versioned dataset, write the unwrapped `item` objects as JSONL, register it with `project_client.datasets.upload_file`, and replace the inline `source` with `{"type":"file_id","id":"<dataset-version-id>"}`. The answers, case identities and grader contract remain identical across the two forms. Use a supported project region, authorized identity and the deployment required by the selected evaluator. Azure receives the selected query, reference and response. [Evaluation prerequisites](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation) · [Result retrieval](https://learn.microsoft.com/en-us/azure/foundry/observability/how-to/cloud-evaluation-results)

## ODH MLflow tracking

The network checker accepts the complete bundled **synthetic** projection. It verifies a pinned digest before opening an MLflow client. Use the output of the projection command above. Use a disposable ODH project and a single writer. The MLflow workspace must match `MLFLOW_WORKSPACE`. The tracking URI must be HTTPS and include the installed server's prefix. With the operator, inspect `status.address.url` or the server's configured `--static-prefix`. A Kubernetes service account can use the `kubernetes-namespaced` MLflow auth provider. Give that account `get`, `list`, `create`, `update` and `delete` on the virtual `experiments` resource in the `mlflow.kubeflow.org` API group in its workspace. Configure the service's public CA using `MLFLOW_TRACKING_SERVER_CERT_PATH`. [ODH operator](https://github.com/opendatahub-io/mlflow-operator) · [MLflow Kubernetes authentication](https://mlflow.org/docs/latest/self-hosting/security/kubernetes/)

In a namespace-scoped Job with the operator's MLflow Python client, mount `mlflow_check.py`, `proof_files.py` and the reviewed projection. Use the image's Python executable with the namespace-scoped tracking environment configured. The verifier disables the MLflow SDK's separate usage reporting before connecting to the selected workspace.

```sh
python3.12 /input/mlflow_check.py /input/projection.json --workspace "$MLFLOW_WORKSPACE"
```

The checker creates one uniquely named experiment and tracks each trial in a run. It records the label, response when present, status, IDs and eligible provenance as params. It calculates exact equality locally on answered rows, stores that score as a metric, then reads all params and metrics back from the service. It reimports into the same experiment, compares server run IDs and attempts to reuse an ID with changed evidence. A conflict stops the import. In a `finally` block it soft-deletes its own experiment and checks its lifecycle state. A later invocation creates a fresh test experiment. MLflow retains soft-deleted records under its own retention settings. Process loss or an interrupted create/delete response can require operator cleanup.

Eight synthetic trials round-tripped through an ODH MLflow tracking service. The baseline had two correct of four attempts, three answers and one timeout. The candidate had three correct of four attempts, three answers and one error. The second import added zero runs. MLflow verified tracking and retrieval of these locally scored fixture answers. The Foundry check exercised six answered rows and two in-memory requests. Azure authentication, submission and service-side grading remain untested.
