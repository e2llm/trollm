import builtins
import hashlib
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from email.message import Message
import os
import shutil
import sys
from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

import case_results
import protocol
import submit
import worker


PHASE_FIXTURE = (Path(__file__).resolve().parents[3] / "apps/desktop/server/tests/fixtures"
                 / "android-phase-metrics-v1.json")
FROZEN_FIXTURE = PHASE_FIXTURE.with_name("frozen-session-metrics-v1.json")


def fixture():
    return {
        "format": "trollm.android-diagnostic.v1", "level": "content", "flowSha256": "1" * 64,
        "casePackSha256": "2" * 64, "evaluationCaseIds": ["test"],
        "models": [{"modelSha256": "3" * 64}],
        "modelCalls": [{"seq": 7, "ms": 3, "caseId": "test", "trialOutcome": "response",
                        "modelIo": {"firstSampledTokenMs": 2}}],
        "deviceSamples": [{"processPssKiB": 101, "thermalStatus": 2},
                          {"processPssKiB": 102, "thermalStatus": 1}],
        "content": {"prompt": "SENSITIVE REVIEWED TEXT"}, "journals": {},
    }


def evalhub_adapter():
    entry = {"casePackSha256": "2" * 64, "modelSha256": "3" * 64,
             "datasetPvc": "internal-cases", "modelUrl": "https://private-model.example/v1",
             "modelAlias": "model", "caseCount": 1, "timeoutSeconds": 30, "secretRef": "private-model-auth"}
    return worker.EvalHub("https://private-eval.example", "private-bearer", "private-tenant", [entry])


def evalhub_response(status, content):
    return addinfourl(io.BytesIO(protocol.canonical(content)), Message(), "https://private-response.example", status)


def evalhub_error(status):
    headers = Message()
    headers["Private-Header"] = "private-header-value"
    return HTTPError("https://private-error.example?key=private-query", status, "private-error-text",
                     headers, io.BytesIO(b"private-error-body"))


class FakeRemote:
    def __init__(self, *, accept_then_lose=False, unavailable=False):
        self.accept_then_lose = accept_then_lose
        self.unavailable = unavailable
        self.created = 0
        self.completed = 0
        self.exists = False

    def prepare(self, key, intent, evidence):
        return {"configuration": "pinned-test", "metrics": worker.metrics_and_pins(evidence)[1]}

    def find(self, key, payload):
        return "retained-id" if self.exists else None

    def create(self, key, payload):
        self.created += 1
        if not self.unavailable:
            self.exists = True
        if self.accept_then_lose or self.unavailable:
            raise OSError("fixture lost response")
        return "retained-id"

    def complete(self, key, payload, remote_id, data, mark_artifact_write):
        self.completed += 1


class DeliveryWorkerTest(unittest.TestCase):
    def test_session_transfer_checks_disclosure_and_exact_bytes_before_accessing_the_receiver(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "selection.json"
            args = ["submit.py", "--receiver", "https://receiver.example.invalid", "store", str(path)]
            raw = FROZEN_FIXTURE.read_bytes()
            digest = worker.sha(raw)
            invalid = protocol.document(raw)
            invalid["hardware"]["filename"] = "private test value"
            for data, flags in (
                (protocol.canonical(invalid), []),
                (raw + b" " * 65536, []),
                (b'{"format":"trollm.frozen-call-results.v1","private":"reply"}', []),
                (b'{"format":"trollm.frozen-call-comparison.v1"}', []),
                (b'{"scope":"frozen_model_calls_and_local_trace"}', []),
                (PHASE_FIXTURE.read_bytes(), ["--session-metrics-only"]),
            ):
                path.write_bytes(data)
                with patch.object(sys, "argv", args + flags), patch.object(submit, "bearer") as token, \
                        patch.object(submit, "receipt") as network, redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        submit.main()
                    token.assert_not_called()
                    network.assert_not_called()
            path.write_bytes(raw)
            with patch.object(sys, "argv", args + ["--session-metrics-only"]), \
                    patch.object(submit, "bearer", return_value="test"), \
                    patch.object(submit, "receipt", return_value={"status": "stored", "sha256": digest}) as network, \
                    redirect_stdout(io.StringIO()) as display:
                submit.main()
            self.assertEqual(display.getvalue().strip(), digest)
            self.assertIn(raw, network.call_args.args)

    def test_staged_frozen_metrics_cannot_trigger_a_content_or_model_evaluation_delivery(self):
        evidence = protocol.document(FROZEN_FIXTURE.read_bytes())
        tags, metrics = worker.metrics_and_pins(evidence)
        self.assertEqual(tags["trollm.report_sha256"], evidence["reportSha256"])
        self.assertEqual(metrics["frozen_case_02_prefill_ms"], 0)
        self.assertEqual(metrics["frozen_worker_thermal_status_observed_max"], 1)
        self.assertEqual(metrics["frozen_worker_process_cpu_observed_delta_ms"], 1311)
        for target, content in (("evalhub", False), ("evalhub-recorded", False), ("mlflow", True)):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                _, path = self.stage(root, evidence, target, content)
                remote = Mock()
                self.assertEqual(worker.process(root, path, remote), "blocked")
                remote.prepare.assert_not_called()
                state = json.loads((root / "state" / path.name).read_bytes())
                self.assertIsNone(state["remoteId"])
                self.assertIsNone(state["requestSha256"])

    def test_store_validates_phase_metrics_before_sending_the_original_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "phase-metrics.json"
            args = ["submit.py", "--receiver", "https://receiver.example.invalid", "store", str(path)]
            raw = PHASE_FIXTURE.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            private_extra = protocol.document(raw)
            private_extra["phases"][0]["prompt"] = "private test content"
            signed_zero = raw.replace(b'"trackId": 0', b'"trackId": -0', 1)
            self.assertNotEqual(signed_zero, raw)
            whole_report = protocol.canonical({"scope": "diagnostic_model_receipts_and_local_trace",
                                               "modelCalls": [{"seq": 1}]})
            for invalid, more_args in ((protocol.canonical(private_extra), []), (raw + b" " * (1024 * 1024), []),
                                       (signed_zero, []), (whole_report, []),
                                       (protocol.canonical(fixture()), ["--phase-metrics-only"])):
                path.write_bytes(invalid)
                with patch.object(sys, "argv", args + more_args), patch.object(submit, "bearer") as token, \
                        patch.object(submit, "receipt") as request, redirect_stderr(io.StringIO()), \
                        self.assertRaises(SystemExit) as stopped:
                    submit.main()
                self.assertEqual(stopped.exception.code, 1)
                token.assert_not_called()
                request.assert_not_called()
            path.write_bytes(raw)
            with patch.object(sys, "argv", args + ["--phase-metrics-only"]), patch.object(submit, "bearer", return_value="test"), \
                    patch.object(submit, "receipt", return_value={"status": "stored", "sha256": digest}) as request, \
                    redirect_stdout(io.StringIO()):
                submit.main()
            request.assert_called_once_with("PUT", f"https://receiver.example.invalid/v1/evidence/{digest}",
                                            raw, "test", None, (200, 201))

    def stage(self, root, document=None, target="mlflow", content=False):
        (root / "queue").mkdir(exist_ok=True)
        (root / "state").mkdir(exist_ok=True)
        data = document if isinstance(document, bytes) else protocol.canonical(fixture() if document is None else document)
        digest = hashlib.sha256(data).hexdigest()
        (root / (digest + ".json")).write_bytes(data)
        mode = f"{target}-content" if content else target
        queued = root / "queue" / f"{digest}.{mode}.json"
        queued.write_bytes(protocol.canonical({
            "format": "trollm.delivery-intent.v1", "sha256": digest,
            "target": target, "includeReviewedContent": content,
        }))
        return digest, queued

    def test_phase_metrics_complete_with_pins_and_no_artifact(self):
        evidence = protocol.document(PHASE_FIXTURE.read_bytes())
        rows = evidence["phases"][0]["railEnergy"]["rails"]
        rows[0]["energyDeltaUj"] = 0
        trace = evidence["traceSha256"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root, evidence)
            client = Mock()
            run = SimpleNamespace(
                info=SimpleNamespace(run_id="phase-run", status="RUNNING", lifecycle_stage="active",
                                     experiment_id="exp"),
                data=SimpleNamespace(tags={}, metrics={}),
            )
            client.get_experiment_by_name.return_value = SimpleNamespace(lifecycle_stage="active", experiment_id="exp")
            client.search_runs.return_value = []

            def create_run(experiment, tags, run_name):
                run.data.tags.update(tags)
                return run

            client.create_run.side_effect = create_run
            client.get_run.return_value = run
            def write_batch(run_id, metrics, *, synchronous):
                self.assertTrue(synchronous)
                run.data.metrics.update(dict(metrics))

            client.log_batch.side_effect = write_batch
            client.set_terminated.side_effect = lambda run_id, status: setattr(run.info, "status", status)
            proxy = Mock()
            adapter = worker.Mlflow(client, "experiment", lambda k, v, *_: (k, v),
                                     "https://mlflow.example", "test", proxy=proxy)
            self.assertEqual(worker.process(root, path, adapter), "completed")
            self.assertEqual(worker.process(root, path, adapter), "completed")
            client.create_run.assert_called_once()
            client.log_batch.assert_called_once()
            proxy.transfer.assert_not_called()
            client.set_tag.assert_not_called()
            self.assertEqual(run.info.status, "FINISHED")
            self.assertEqual(run.data.tags, {
                "trollm.delivery_id": f"{digest}.metrics", "trollm.reviewed_content": "false",
                "trollm.measurement_source": "operator-supplied-host-perfetto", "trollm.trace_sha256": trace,
                "trollm.checkpoint_sha256": evidence["checkpointSha256"],
                "trollm.analysis_sha256": evidence["analysisSha256"],
                "trollm.phase_receipt_seq": "all", "trollm.phase_kind": "all",
                "trollm.phase_cpu_scheduling": "true", "trollm.phase_rail_energy": "true",
            })
            metrics = run.data.metrics
            self.assertEqual(metrics["phase_coverage_matched_count"], 1)
            self.assertEqual(metrics["phase_coverage_absent_count"], 2)
            self.assertEqual(metrics["phase_4_decode_duration_ns"], 60000000)
            self.assertEqual(metrics["phase_4_decode_cpu_marker_thread_observed_running_ns"], 34000000)
            self.assertEqual(metrics["phase_4_decode_cpu_known_process_threads_observed_running_ns"], 80000000)
            self.assertEqual(metrics[f"phase_4_decode_rail_{trace}_0_energy_delta_uj"], 0)
            self.assertEqual(metrics[f"phase_4_decode_rail_{trace}_1_energy_delta_uj"], 56)
            self.assertEqual(metrics[f"phase_4_decode_rail_{trace}_2_status_single_sample_time"], 1)
            self.assertEqual(metrics[f"phase_4_decode_rail_{trace}_2_sample_count"], 1)
            self.assertNotIn(f"phase_4_decode_rail_{trace}_2_covered_ns", metrics)
            self.assertNotIn(f"phase_4_decode_rail_{trace}_2_energy_delta_uj", metrics)
            state, _ = worker.load(root / "state" / path.name, 4096)
            self.assertEqual((state["state"], state["remoteId"], state["artifactWriteStarted"]),
                             ("completed", "phase-run", False))
            self.assertEqual((root / f"{digest}.json").read_bytes(), protocol.canonical(evidence))

    def test_finished_run_repairs_missing_metrics_before_readback(self):
        client = Mock()
        run = SimpleNamespace(info=SimpleNamespace(experiment_id="exp", lifecycle_stage="active", status="FINISHED"),
                              data=SimpleNamespace(tags={}, metrics={"already_recorded": 1}))
        client.get_run.return_value = run
        history = []

        def persist(run_id, metrics, *, synchronous=False):
            if synchronous:
                history.extend(metrics)
                run.data.metrics.update(dict(metrics))

        client.log_batch.side_effect = persist
        payload = {"metrics": {"already_recorded": 1, "missing": 0}, "tags": {}, "includeReviewedContent": False}
        with patch.dict(os.environ, {"MLFLOW_ENABLE_ASYNC_LOGGING": "true", "MLFLOW_DISABLE_TELEMETRY": "false"}):
            adapter = worker.Mlflow(client, "experiment", lambda k, v, *_: (k, v), "https://mlflow.example", None)
            self.assertEqual(os.environ["MLFLOW_DISABLE_TELEMETRY"], "true")
            adapter.experiment = "exp"
            for _ in range(2):
                adapter.complete("a" * 64, payload, "existing-run", b"", self.fail)
        self.assertEqual(history, [("missing", 0)])
        client.set_terminated.assert_not_called()

    def test_phase_metrics_preflight_blocks_forged_intents_and_non_numeric_content(self):
        raw = PHASE_FIXTURE.read_bytes()
        evidence = protocol.document(raw)
        forged = evidence | {"level": "content", "journals": {}, "casePackSha256": "2" * 64}
        duplicate = raw.replace(b'"receiptSeq": null', b'"receiptSeq": null, "receiptSeq": null', 1)
        self.assertNotEqual(duplicate, raw)
        oversized = raw.ljust(worker.phase_metrics.MAX_BYTES + 1)
        signed_zero = raw.replace(b'"trackId": 0', b'"trackId": -0', 1)
        self.assertNotEqual(signed_zero, raw)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = Mock()
            mlflow = worker.Mlflow(client, "experiment", Mock(), "https://mlflow.example", "test")
            for document, target, content, adapter in (
                (evidence, "evalhub", False, Mock()),
                (forged, "evalhub", False, Mock()),
                (evidence, "mlflow", True, mlflow),
                (forged, "mlflow", True, mlflow),
                (forged, "mlflow", False, mlflow),
                (duplicate, "mlflow", False, mlflow),
                (oversized, "mlflow", False, mlflow),
                (signed_zero, "mlflow", False, mlflow),
            ):
                with self.subTest(target=target, content=content, forged=document is forged):
                    _, path = self.stage(root, document, target, content)
                    self.assertEqual(worker.process(root, path, adapter), "blocked")
                    state, _ = worker.load(root / "state" / path.name, 4096)
                    self.assertEqual((state["reasonCode"], state["requestSha256"], state["remoteId"]),
                                     ("invalid-evidence", None, None))
                    if target == "evalhub":
                        adapter.prepare.assert_not_called()
            client.get_experiment_by_name.assert_not_called()
            self.assertEqual(client.mock_calls, [])
        intent = {"target": "mlflow", "includeReviewedContent": False}
        with self.assertRaisesRegex(protocol.EvidenceError, "numeric MLflow"):
            evalhub_adapter().prepare("a" * 64, intent, evidence)
        with self.assertRaisesRegex(protocol.EvidenceError, "numeric MLflow"):
            mlflow.prepare("a" * 64, intent | {"includeReviewedContent": True}, evidence)
        self.assertEqual(client.mock_calls, [])

    def test_reconciles_lost_response_once_after_positive_lookup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root)
            adapter = FakeRemote(accept_then_lose=True)
            with self.assertRaises(OSError):
                worker.process(root, path, adapter)
            state, _ = worker.load(root / "state" / path.name, 4096)
            self.assertEqual(state["state"], "fenced")
            self.assertEqual(worker.process(root, path, adapter), "completed")
            self.assertEqual(worker.process(root, path, adapter), "completed")
            self.assertEqual((adapter.created, adapter.completed), (1, 1))
            self.assertEqual((root / (digest + ".json")).read_bytes(), protocol.canonical(fixture()))

    def test_ambiguous_create_and_tampered_input_are_never_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root)
            adapter = FakeRemote(unavailable=True)
            with self.assertRaises(OSError):
                worker.process(root, path, adapter)
            self.assertEqual(worker.process(root, path, adapter), "fenced")
            self.assertEqual(adapter.created, 1)
            (root / (digest + ".json")).write_bytes(b"{}")
            self.assertEqual(worker.process(root, path, adapter), "fenced")
            self.assertEqual(adapter.created, 1)

    def test_durable_preflight_statuses_are_sanitized_and_retry_only_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, path = self.stage(root, document={"format": "invalid"})
            adapter = FakeRemote()
            self.assertEqual(worker.process(root, path, adapter), "blocked")
            self.assertEqual(worker.process(root, path, adapter), "blocked")
            self.assertEqual(adapter.created, 0)
            blocked, _ = worker.load(root / "state" / path.name, 4096)
            self.assertEqual(blocked["reasonCode"], "invalid-evidence")
            self.assertIsNone(blocked["requestSha256"])
            _, pending = self.stage(root)
            self.assertEqual(worker.process(root, pending, worker.UnavailableTarget()), "error")
            error, _ = worker.load(root / "state" / pending.name, 4096)
            self.assertEqual(error["reasonCode"], "target-unavailable")
            self.assertEqual(worker.process(root, pending, adapter), "completed")

    def test_sdk_policy_precedes_import_and_overrides_inherited_settings(self):
        observed = {}
        telemetry_on_import = []
        mlflow = ModuleType("mlflow")
        entities = ModuleType("mlflow.entities")
        entities.Metric = object()
        workspace_context = ModuleType("mlflow.utils.workspace_context")
        workspace = "stale-workbench-workspace"

        def set_workspace(value):
            nonlocal workspace
            workspace = value

        workspace_context.get_request_workspace = lambda: workspace
        mlflow.set_workspace = set_workspace
        original_import = builtins.__import__

        def checked_import(name, *args, **kwargs):
            if name == "mlflow" or name == "mlflow.entities":
                telemetry_on_import.append(os.environ.get("MLFLOW_DISABLE_TELEMETRY"))
            return original_import(name, *args, **kwargs)

        def client(tracking_uri):
            observed.update({name: os.environ[name] for name in (
                "MLFLOW_ALLOW_HTTP_REDIRECTS", "MLFLOW_HTTP_REQUEST_MAX_RETRIES",
                "MLFLOW_TRACKING_INSECURE_TLS", "MLFLOW_DISABLE_TELEMETRY",
            )})
            return SimpleNamespace(tracking_uri=tracking_uri)

        mlflow.MlflowClient = client
        sdk = {"mlflow": mlflow, "mlflow.entities": entities, "mlflow.utils.workspace_context": workspace_context}
        with patch.dict(sys.modules, sdk), patch.dict(os.environ, {
            "MLFLOW_TRACKING_URI": "https://tracking.example",
            "MLFLOW_TRACKING_TOKEN": "fixture-token",
            "TROLLM_MLFLOW_EXPERIMENT": "fixture",
            "MLFLOW_ALLOW_HTTP_REDIRECTS": "true",
            "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "9",
            "MLFLOW_TRACKING_INSECURE_TLS": "true",
            "MLFLOW_DISABLE_TELEMETRY": "false",
        }), patch.object(builtins, "__import__", checked_import):
            os.environ.pop("MLFLOW_WORKSPACE", None)
            adapter = worker.mlflow_from_environment()
            self.assertIsNone(adapter.workspace)
            self.assertIs(adapter.request_workspace, workspace_context.get_request_workspace)
            self.assertIsNone(workspace)
            os.environ["MLFLOW_WORKSPACE"] = "configured"
            adapter = worker.mlflow_from_environment()
            self.assertEqual(workspace, "configured")
            self.assertEqual(adapter.workspace, "configured")
            os.environ.pop("MLFLOW_WORKSPACE")
            with patch.object(mlflow, "set_workspace", return_value=None), \
                    self.assertRaisesRegex(protocol.EvidenceError, "workspace context differs"):
                worker.mlflow_from_environment()
        self.assertEqual(telemetry_on_import, ["true", "true"] * 3)
        self.assertEqual(observed, {
            "MLFLOW_ALLOW_HTTP_REDIRECTS": "false", "MLFLOW_HTTP_REQUEST_MAX_RETRIES": "0",
            "MLFLOW_TRACKING_INSECURE_TLS": "false", "MLFLOW_DISABLE_TELEMETRY": "true",
        })

    def test_artifact_redirect_never_contacts_new_origin(self):
        requests = []

        class RedirectFixture(HTTPSHandler):
            def https_open(self, request):
                requests.append((request.full_url, request.get_method(), request.get_header("Authorization"), request.data))
                headers = Message()
                headers["Location"] = "https://other.example/would-leak"
                response = addinfourl(io.BytesIO(b""), headers, request.full_url, 307)
                response.msg = "temporary redirect"
                return response

        transport = worker.TrackingArtifactProxy("https://tracking.example/mlflow", "test-workspace", "fixture-token")
        transport.opener = build_opener(ProxyHandler({}), worker.NoRedirect(), RedirectFixture())
        for data in (None, b"reviewed synthetic bytes"):
            with self.assertRaises(worker.TargetUnavailable):
                transport.transfer("/approved/run/artifacts", data)
        self.assertEqual(requests, [
            ("https://tracking.example/mlflow/api/2.0/mlflow-artifacts/artifacts/approved/run/artifacts/reviewed-diagnostic.json",
             "GET", "Bearer fixture-token", None),
            ("https://tracking.example/mlflow/api/2.0/mlflow-artifacts/artifacts/approved/run/artifacts/reviewed-diagnostic.json",
             "PUT", "Bearer fixture-token", b"reviewed synthetic bytes"),
        ])

    def test_separate_content_intent_is_distinct_from_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, metrics = self.stage(root)
            _, content = self.stage(root, content=True)
            self.assertNotEqual(metrics, content)
            adapter = FakeRemote()
            self.assertEqual(worker.process(root, metrics, adapter), "completed")
            self.assertEqual(worker.process(root, content, adapter), "completed")
            self.assertEqual(len(list((root / "state").glob("*.json"))), 2)

    def test_metrics_and_evalhub_request_are_allowlisted_projections(self):
        tags, metrics = worker.metrics_and_pins(fixture())
        self.assertEqual(tags["trollm.model_1_sha256"], "3" * 64)
        self.assertEqual(metrics["case_response_calls"], 1)
        self.assertEqual(metrics["max_sampled_process_pss_kib"], 102)
        self.assertEqual(metrics["call_7_firstSampledTokenMs"], 2)
        entry = {"casePackSha256": "2" * 64, "modelSha256": "3" * 64,
                 "datasetPvc": "internal-cases", "modelUrl": "https://model.example/v1",
                 "modelAlias": "model", "caseCount": 1, "timeoutSeconds": 30, "secretRef": "model-auth"}
        adapter = worker.EvalHub("https://eval.example", "fixture-token", None, [entry])
        result = adapter.prepare("a" * 64, {}, fixture())
        staged = result["request"]["benchmarks"][0]
        self.assertEqual(staged["test_data_ref"]["pvc"]["claim_name"], "internal-cases")
        self.assertEqual(staged["parameters"]["task_args"]["case_pack_sha256"], "2" * 64)
        self.assertNotIn("SENSITIVE", str(result))
        invalid = fixture() | {"casePackSha256": "0" * 64}
        with self.assertRaisesRegex(protocol.EvidenceError, "allowlisted"):
            adapter.prepare("a" * 64, {}, invalid)

    def test_hardware_metrics_keep_numeric_observations_and_offsets(self):
        from test_hardware_profile import checkpoint
        doc = checkpoint()
        doc["content"] = {"prompt": "PRIVATE SAMPLE TEXT"}
        tags, metrics = worker.metrics_and_pins(doc)
        self.assertEqual(metrics["app_process_cpu_ms_observed_delta"], 450)
        self.assertEqual(metrics["system_min_sampled_available_bytes_offset_ms"], 250)
        self.assertEqual(metrics["whole_battery_remaining_nwh_last"], 0)
        self.assertNotIn("whole_battery_remaining_nwh_first", metrics)
        self.assertTrue(all(type(n) in (int, float) for n in metrics.values()))
        for sensitive in ("PRIVATE SAMPLE TEXT", "private firmware detail"):
            self.assertNotIn(sensitive, json.dumps([tags, metrics]))

    def test_fixed_model_check_trials_stay_separate_from_reviewed_cases(self):
        source = Path(__file__).resolve().parents[1] / "fixtures/android-model-check-stub-v1.json"
        doc = json.loads(source.read_bytes())
        tags, metrics = worker.metrics_and_pins(doc)
        self.assertEqual(tags["trollm.model_check_references_sha256"], doc["modelCheck"]["referencesSha256"])
        self.assertEqual(metrics["model_check_distinct_cases"], 2)
        self.assertEqual(metrics["model_check_planned_trials"], 7)
        self.assertEqual(metrics["model_check_unverified"], 7)
        self.assertNotIn("reviewed_cases", metrics)
        self.assertNotIn("trollm.case_pack_sha256", tags)
        adapter = worker.EvalHub("https://evaluation.example", "fixture-token", None, [])
        for snapshot in (doc, doc | {"casePackSha256": "2" * 64, "evaluationCaseIds": ["case"]}):
            with self.assertRaisesRegex(protocol.EvidenceError, "local workload"):
                adapter.prepare("a" * 64, {}, snapshot)

    def test_evalhub_positive_lookup_requires_exact_case_dataset_auth_and_digest(self):
        entry = {"casePackSha256": "2" * 64, "modelSha256": "3" * 64,
                 "datasetPvc": "internal-cases", "modelUrl": "https://model.example/v1",
                 "modelAlias": "model", "caseCount": 1, "timeoutSeconds": 30, "secretRef": "model-auth"}
        adapter = worker.EvalHub("https://eval.example", "fixture-token", None, [entry])
        key = "a" * 64
        payload = adapter.prepare(key, {}, fixture())
        readback = payload["request"] | {"resource": {"id": "known-job"}}
        calls = []

        def request(operation, method, path, expected):
            calls.append(path)
            return {"items": [readback]} if path.startswith("?") else readback

        adapter.request = request
        self.assertEqual(adapter.find(key, payload), "known-job")
        self.assertEqual(calls[-1], "/known-job")
        readback["tags"] = []
        with self.assertRaisesRegex(protocol.EvidenceError, "exact"):
            adapter.find(key, payload)

    def test_evalhub_create_http_failure_survives_reconciliation_and_logs_no_private_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root, target="evalhub")
            state_path = root / "state" / path.name
            adapter = evalhub_adapter()
            with patch.object(adapter.opener, "open", side_effect=[
                evalhub_response(200, {"items": []}), evalhub_error(422),
                evalhub_error(429), evalhub_error(502), evalhub_response(200, {"items": []}),
            ]) as opened, redirect_stderr(io.StringIO()) as errors:
                for expected in ({"create": 422}, {"create": 422, "lookup": 429},
                                 {"create": 422, "lookup": 502}, {"create": 422, "lookup": 502}):
                    self.assertTrue(worker.run(root, {"evalhub": adapter}))
                    self.assertEqual(worker.evalhub_http_evidence(root, digest)["historicalHttpFailures"], expected)
                self.assertEqual([call.args[0].get_method() for call in opened.call_args_list],
                                 ["GET", "POST", "GET", "GET", "GET"])
            state, raw = worker.load(state_path, 4096)
            self.assertEqual(set(state), {"format", "state", "intentSha256", "requestSha256", "remoteId",
                                          "artifactWriteStarted"})
            self.assertEqual(state["state"], "fenced")
            self.assertIsNone(state["remoteId"])
            self.assertIn("[create HTTP 422]", errors.getvalue())
            self.assertIn("[lookup HTTP 429]", errors.getvalue())
            with patch.object(sys, "argv", ["worker.py", "--root", directory, "--evalhub-http-evidence", digest]), \
                    patch.object(worker, "adapters_from_environment", side_effect=AssertionError), \
                    redirect_stdout(io.StringIO()) as displayed:
                self.assertEqual(worker.main(), 0)
            expected = {"historicalHttpFailures": {"create": 422, "lookup": 502},
                        "intentSha256": state["intentSha256"], "requestSha256": state["requestSha256"]}
            self.assertEqual(json.loads(displayed.getvalue()), expected)
            side = worker.http_evidence_path(state_path).read_text()
            for value in (side, raw.decode(), displayed.getvalue(), errors.getvalue()):
                self.assertNotIn("private-", value)
            # v1 workers rewrite the same fence on every zero-match lookup.
            worker.atomic_json(state_path, state)
            self.assertEqual(state_path.read_bytes(), raw)
            self.assertEqual(worker.evalhub_http_evidence(root, digest), expected)
            with tempfile.TemporaryDirectory() as restored:
                copy = shutil.copytree(root, Path(restored) / "receiver", copy_function=shutil.copy2)
                self.assertEqual(worker.evalhub_http_evidence(copy, digest), expected)
            # The v1 state alone is still sufficient to fence a legacy retry.
            worker.http_evidence_path(state_path).unlink()
            with patch.object(adapter.opener, "open", return_value=evalhub_response(200, {"items": []})) as opened:
                self.assertEqual(worker.process(root, path, adapter), "fenced")
                self.assertEqual([call.args[0].get_method() for call in opened.call_args_list], ["GET"])
            self.assertEqual(worker.evalhub_http_evidence(root, digest), {})

    def test_evalhub_lookup_keeps_preflight_reason_and_attributes_historical_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root, target="evalhub")
            state_path = root / "state" / path.name
            adapter = evalhub_adapter()
            # urllib can return an unexpected successful status without raising HTTPError.
            with patch.object(adapter.opener, "open", return_value=evalhub_response(204, {})) as opened, \
                    redirect_stderr(io.StringIO()) as errors:
                self.assertTrue(worker.run(root, {"evalhub": adapter}))
                self.assertEqual([call.args[0].get_method() for call in opened.call_args_list], ["GET"])
            self.assertIn("delivery error [lookup HTTP 204]", errors.getvalue())
            observation = worker.evalhub_http_evidence(root, digest)
            self.assertEqual(observation["historicalHttpFailures"], {"lookup": 204})
            request = adapter.prepare(digest, {}, fixture())
            self.assertEqual(observation["requestSha256"], worker.sha(protocol.canonical(request)))
            state, _ = worker.load(state_path, 4096)
            self.assertEqual((state["state"], state["reasonCode"]), ("error", "target-unavailable"))
            self.assertIsNone(state["requestSha256"])
            with patch.object(adapter.opener, "open", side_effect=evalhub_error("503")):
                self.assertEqual(worker.process(root, path, adapter), "error")
            self.assertEqual(worker.load(state_path, 4096)[0], state)
            self.assertEqual(worker.evalhub_http_evidence(root, digest), observation)

    def test_evalhub_lookup_readback_failure_is_labeled_by_actual_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root, target="evalhub")
            adapter = evalhub_adapter()
            match = {"name": f"trollm-{digest}", "resource": {"id": "matched-job"}}
            with patch.object(adapter.opener, "open", side_effect=[
                evalhub_response(200, {"items": [match]}), evalhub_error(403),
            ]) as opened:
                self.assertEqual(worker.process(root, path, adapter), "error")
            self.assertEqual([call.args[0].get_method() for call in opened.call_args_list], ["GET", "GET"])
            self.assertEqual(worker.evalhub_http_evidence(root, digest)["historicalHttpFailures"], {"readback": 403})

    def test_evalhub_http_evidence_cli_rejects_mismatch_and_unreadable_or_corrupt_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root, target="evalhub")
            state_path = root / "state" / path.name
            side_path = worker.http_evidence_path(state_path)
            args = ["worker.py", "--root", directory, "--evalhub-http-evidence", digest]

            with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(worker.main(), 0)
                self.assertEqual(json.loads(output.getvalue()), {})

            adapter = evalhub_adapter()
            with patch.object(adapter.opener, "open", side_effect=[
                evalhub_response(200, {"items": []}), evalhub_error(422),
            ]), self.assertRaises(worker.EvalHubHttpError):
                worker.process(root, path, adapter)
            evidence = worker.evalhub_http_evidence(root, digest)

            def assert_unverifiable():
                with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output, \
                        redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as failure:
                    worker.main()
                self.assertEqual(failure.exception.code, 1)
                self.assertEqual(output.getvalue(), "")
                self.assertEqual(errors.getvalue(), "Could not verify local EvalHub HTTP evidence.\n")

            for invalid in (evidence | {"intentSha256": "0" * 64}, evidence | {"requestSha256": "0" * 64},
                            evidence | {"historicalHttpFailures": {"lookup": 600}},
                            evidence | {"historicalHttpFailures": {"readback": True}},
                            evidence | {"historicalHttpFailures": {"private-operation": 503}}):
                worker.atomic_json(side_path, invalid)
                assert_unverifiable()
            side_path.write_bytes(b"invalid private-body")
            assert_unverifiable()
            side_path.unlink()
            side_path.mkdir()
            assert_unverifiable()
            # An unreadable optional receipt leaves the fence and retry policy intact.
            with patch.object(adapter.opener, "open", side_effect=evalhub_error(429)) as opened, \
                    redirect_stderr(io.StringIO()) as errors:
                self.assertTrue(worker.run(root, {"evalhub": adapter}))
            self.assertIn("[lookup HTTP 429]", errors.getvalue())
            self.assertEqual([call.args[0].get_method() for call in opened.call_args_list], ["GET"])
            self.assertEqual(worker.load(state_path, 4096)[0]["state"], "fenced")

    def test_evalhub_http_evidence_write_error_does_not_prevent_fencing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root, target="evalhub")
            state_path = root / "state" / path.name
            adapter = evalhub_adapter()
            replace = os.replace

            def fail_side_write(source, target):
                if target == worker.http_evidence_path(state_path):
                    raise PermissionError("private-filesystem-error")
                return replace(source, target)

            with patch.object(adapter.opener, "open", side_effect=[
                evalhub_response(200, {"items": []}), evalhub_error(503),
            ]), patch.object(worker.os, "replace", side_effect=fail_side_write), \
                    redirect_stderr(io.StringIO()) as errors:
                self.assertTrue(worker.run(root, {"evalhub": adapter}))
            self.assertIn("[create HTTP 503]", errors.getvalue())
            self.assertNotIn("private-", errors.getvalue())
            self.assertEqual(worker.load(state_path, 4096)[0]["state"], "fenced")
            self.assertEqual(worker.evalhub_http_evidence(root, digest), {})

    def test_evalhub_reconciliation_interruption_keeps_original_create_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, path = self.stage(root, target="evalhub")
            state_path = root / "state" / path.name
            adapter = evalhub_adapter()
            replace = os.replace

            def interrupted(source, target):
                if target == state_path and worker.load(Path(source), 4096)[0]["state"] == "fenced":
                    raise OSError("state rename interrupted")
                return replace(source, target)

            with patch.object(adapter.opener, "open", side_effect=[
                evalhub_response(200, {"items": []}), evalhub_error(503),
            ]), \
                    patch.object(worker.os, "replace", side_effect=interrupted), self.assertRaises(OSError):
                worker.process(root, path, adapter)
            self.assertEqual(worker.load(state_path, 4096)[0]["state"], "creating")
            self.assertEqual(worker.evalhub_http_evidence(root, digest)["historicalHttpFailures"], {"create": 503})
            with patch.object(adapter.opener, "open", return_value=evalhub_response(200, {"items": []})) as opened:
                self.assertEqual(worker.process(root, path, adapter), "fenced")
            self.assertEqual([call.args[0].get_method() for call in opened.call_args_list], ["GET"])

            request = adapter.prepare(digest, {}, fixture())["request"]
            job = request | {"resource": {"id": "verified-job"}}
            with patch.object(adapter.opener, "open", side_effect=[
                evalhub_response(200, {"items": [job]}), evalhub_response(200, job), evalhub_error(403),
            ]) as opened, self.assertRaises(worker.EvalHubHttpError):
                worker.process(root, path, adapter)
            self.assertEqual([call.args[0].get_method() for call in opened.call_args_list], ["GET"] * 3)
            evidence = worker.evalhub_http_evidence(root, digest)
            self.assertEqual(evidence["historicalHttpFailures"], {"create": 503, "readback": 403})
            with patch.object(adapter.opener, "open", return_value=evalhub_response(200, job)) as opened:
                self.assertEqual(worker.process(root, path, adapter), "completed")
            self.assertEqual([call.args[0].get_method() for call in opened.call_args_list], ["GET"])
            self.assertEqual(worker.evalhub_http_evidence(root, digest), evidence)

    def test_evalhub_pinned_profile_is_submitted_and_checked_verbatim(self):
        profile = {"format": protocol.EVALHUB_PROFILE, "maxTokens": 24, "temperature": 0,
                   "topP": 1, "seed": None, "requestTimeoutSeconds": 120}
        raw = protocol.canonical(profile)
        entry = {"casePackSha256": "2" * 64, "modelSha256": "3" * 64,
                 "datasetPvc": "internal-cases", "modelUrl": "https://model.example/v1",
                 "modelAlias": "model", "caseCount": 1, "timeoutSeconds": 300, "secretRef": "model-auth",
                 "requestProfile": profile, "requestProfileSha256": worker.sha(raw)}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "allowlist.json"
            path.write_bytes(protocol.canonical({"format": "trollm.evalhub-handoffs.v1", "entries": [entry]}))
            adapter = worker.EvalHub("https://eval.example", "fixture-token", None, worker.load_handoffs(path))
            key = "a" * 64
            payload = adapter.prepare(key, {}, fixture())
            args = payload["request"]["benchmarks"][0]["parameters"]["task_args"]
            self.assertEqual(args["request_profile_json"], raw.decode())
            self.assertEqual(args["request_profile_sha256"], worker.sha(raw))
            self.assertNotIn("write_adapter_log", args)
            readback = protocol.document(protocol.canonical(payload["request"])) | {"resource": {"id": "job"}}
            adapter.request = lambda *_args: readback
            adapter.complete(key, payload, "job", None, None)
            readback["benchmarks"][0]["parameters"]["task_args"]["request_profile_json"] += " "
            with self.assertRaisesRegex(protocol.EvidenceError, "readback differs"):
                adapter.complete(key, payload, "job", None, None)
            entry["requestProfileSha256"] = "0" * 64
            path.write_bytes(protocol.canonical({"format": "trollm.evalhub-handoffs.v1", "entries": [entry]}))
            with self.assertRaisesRegex(protocol.EvidenceError, "fingerprint"):
                worker.load_handoffs(path)

    def test_broken_provider_initialization_leaves_other_provider_running(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.stage(root)
            _, evalhub = self.stage(root, target="evalhub")
            healthy = FakeRemote()
            errors = io.StringIO()
            with patch.dict(os.environ, {"TROLLM_DELIVERY_TARGETS": "mlflow,evalhub"}), \
                    patch.object(worker, "mlflow_from_environment", side_effect=RuntimeError("private-body")), \
                    patch.object(worker, "evalhub_from_environment", return_value=healthy), redirect_stderr(errors):
                self.assertTrue(worker.run(root, worker.adapters_from_environment()))
            self.assertEqual(healthy.completed, 1)
            self.assertTrue((root / "state" / evalhub.name).exists())
            self.assertNotIn("private-body", errors.getvalue())
            self.assertLess(len(errors.getvalue()), 512)

    def test_portable_results_verify_full_pack_and_trial_pins(self):
        examples = Path(__file__).resolve().parents[1] / "examples"
        envelope = protocol.document(case_results.prepare(examples / "cases.json", [examples / "observations.jsonl"]))
        tags, metrics = worker.metrics_and_pins(envelope)
        self.assertEqual(metrics["reviewed_cases"], 4)
        self.assertEqual(len([key for key in metrics if key.startswith("trial_")]), 8)
        self.assertEqual(tags["trollm.case_pack_sha256"], envelope["casePackSha256"])
        with self.assertRaisesRegex(protocol.EvidenceError, "differs"):
            case_results.checked(envelope | {"casePackSha256": "a" * 64})

    def test_mlflow_metrics_never_publish_reviewed_text(self):
        class Client:
            def __init__(self):
                self.run = None

            def get_experiment_by_name(self, name):
                return SimpleNamespace(lifecycle_stage="active", experiment_id="exp")

            def search_runs(self, *args, **kwargs):
                return [self.run] if self.run else []

            def create_run(self, experiment, tags, run_name):
                self.run = SimpleNamespace(
                    info=SimpleNamespace(run_id="remote-id", status="RUNNING", lifecycle_stage="active",
                                         experiment_id=experiment, artifact_uri="mlflow-artifacts:/approved/run/artifacts"),
                    data=SimpleNamespace(tags=tags, metrics={}),
                )
                return self.run

            def get_run(self, run_id):
                return self.run

            def log_batch(self, run_id, metrics, *, synchronous):
                assert synchronous
                self.run.data.metrics.update(dict(metrics))

            def set_tag(self, run_id, name, value, *, synchronous):
                assert synchronous
                self.run.data.tags[name] = value

            def set_terminated(self, run_id, status):
                self.run.info.status = status

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, path = self.stage(root)
            client = Client()
            adapter = worker.Mlflow(client, "experiment", lambda k, v, *_: (k, v), "https://mlflow.example", "test")
            self.assertEqual(worker.process(root, path, adapter), "completed")
            self.assertEqual(client.run.info.status, "FINISHED")
            self.assertNotIn("SENSITIVE", str(client.run.data))
            self.assertEqual(client.run.data.metrics["call_7_ms"], 3)
            self.assertFalse(hasattr(client, "artifact"))

            class StreamProxy:
                retained = None
                puts = 0

                def transfer(self, path, data=None):
                    assert path == "/approved/run/artifacts"
                    if data is None:
                        return self.retained
                    self.puts += 1
                    raise OSError("fixture lost artifact response")

            digest, artifact_intent = self.stage(root, content=True)
            artifact_client = Client()
            proxy = StreamProxy()
            artifact_adapter = worker.Mlflow(artifact_client, "experiment", lambda k, v, *_: (k, v),
                                             "https://mlflow.example", "test", proxy=proxy)
            with self.assertRaises(OSError):
                worker.process(root, artifact_intent, artifact_adapter)
            state, _ = worker.load(root / "state" / artifact_intent.name, 4096)
            self.assertTrue(state["artifactWriteStarted"])
            self.assertEqual(state["state"], "fenced")
            with self.assertRaisesRegex(protocol.EvidenceError, "Previous artifact write"):
                worker.process(root, artifact_intent, artifact_adapter)
            self.assertEqual(proxy.puts, 1)
            proxy.retained = (root / f"{digest}.json").read_bytes()
            self.assertEqual(worker.process(root, artifact_intent, artifact_adapter), "completed")
            self.assertEqual(hashlib.sha256(proxy.retained).hexdigest(), digest)
            self.assertIn(b"SENSITIVE REVIEWED TEXT", proxy.retained)
            self.assertEqual(proxy.puts, 1)


if __name__ == "__main__":
    unittest.main()
