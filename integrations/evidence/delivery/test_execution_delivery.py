import io
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import publish_execution
import submit
import worker
from worker import execution_metrics, protocol


class TrackingClient:
    def __init__(self):
        self.runs = {}
        self.history = {}
        self.writes = []
        self.searches = []
        self.visible = True

    def get_experiment_by_name(self, name):
        return SimpleNamespace(experiment_id=name, lifecycle_stage="active")

    def search_runs(self, experiments, *, filter_string, max_results, run_view_type):
        self.searches.append(filter_string)
        tag, value = filter_string.split("`")[1], filter_string.split("'")[1]
        return [run for run in self.runs.values() if self.visible and run.info.experiment_id in experiments
                and run.data.tags.get(tag) == value]

    def create_run(self, experiment, *, tags, run_name):
        remote_id = f"run-{len(self.runs) + 1}"
        run = SimpleNamespace(info=SimpleNamespace(run_id=remote_id, experiment_id=experiment,
                                                   lifecycle_stage="active", status="RUNNING"),
                              data=SimpleNamespace(tags=tags.copy(), metrics={}))
        self.runs[remote_id] = run
        self.writes.append(("create", remote_id))
        return run

    def get_run(self, remote_id):
        return self.runs[remote_id]

    def get_metric_history(self, remote_id, key):
        return self.history.get((remote_id, key), [])

    def log_batch(self, remote_id, *, metrics, synchronous):
        assert synchronous
        self.writes.append(("metrics", remote_id))
        for metric in metrics:
            self.history.setdefault((remote_id, metric.key), []).append(metric)
            self.runs[remote_id].data.metrics[metric.key] = metric.value

    def set_terminated(self, remote_id, status):
        self.writes.append(("finish", remote_id))
        self.runs[remote_id].info.status = status


def metric(key, value, timestamp, step, **dimensions):
    return SimpleNamespace(key=key, value=value, timestamp=timestamp, step=step, **dimensions)


class ExecutionDeliveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.queue = self.root / "queue"
        self.queue.mkdir(mode=0o700)
        self.client = TrackingClient()
        self.proxy = Mock()
        self.adapter = worker.Mlflow(self.client, "experiment", metric, "https://tracking.example", "workspace",
                                     proxy=self.proxy)
        main, proxy = self.root / "main.jsonl", self.root / "proxy.jsonl"
        records = [{"runId": "private-example-run", "seq": index, "ts": index, **event}
                   for index, event in enumerate(({"type": "run_started", "plan": "example", "sha256": "1" * 64},
                                                  {"type": "run_ended", "outcome": "succeeded"}), 1)]
        main.write_bytes(b"\n".join(map(protocol.canonical, records)))
        proxy.write_bytes(protocol.canonical({"runId": "private-example-run", "seq": 1, "ts": 1,
                                             "type": "cache_miss"}) + b"\n")
        self.evidence = execution_metrics.build(main, proxy)
        self.alternative = execution_metrics.build(main)
        self.digest = worker.sha(protocol.canonical(self.evidence))

    def stage(self, evidence, target="mlflow", content=False):
        data = protocol.canonical(evidence)
        digest = worker.sha(data)
        (self.root / f"{digest}.json").write_bytes(data)
        path = self.queue / f"{digest}.{target}{'-content' if content else ''}.json"
        path.write_bytes(protocol.canonical({"format": "trollm.delivery-intent.v1", "sha256": digest,
                                             "target": target, "includeReviewedContent": content}))
        return path

    def publish(self, evidence=None, adapter=None):
        evidence = self.evidence if evidence is None else evidence
        return worker.publish_execution(self.state, worker.sha(protocol.canonical(evidence)), evidence,
                                        adapter or self.adapter)

    def test_workbench_and_receiver_share_one_read_back_record(self):
        queued = self.stage(self.evidence)
        archive = self.root / f"{self.digest}.json"
        output = io.StringIO()
        with patch.object(sys, "argv", ["publish_execution.py", str(archive), "--state-dir", str(self.state)]), \
                patch.object(worker, "mlflow_from_environment", return_value=self.adapter), redirect_stdout(output):
            publish_execution.main()
        self.assertEqual(protocol.document(output.getvalue().encode()), {
            "archiveSha256": self.digest, "executionSha256": self.evidence["executionSha256"],
            "remoteId": "run-1", "status": "completed",
        })
        writes = list(self.client.writes)
        self.assertEqual(worker.process(self.root, queued, self.adapter), "completed")
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertEqual(self.client.writes, writes)
        self.assertFalse(worker.run(self.root, {"mlflow": self.adapter}))
        self.assertEqual([op for op, _ in writes].count("create"), 1)
        self.assertEqual(self.client.searches, [f"tags.`trollm.execution_sha256` = '{self.evidence['executionSha256']}'"] * 3)
        run = self.client.runs["run-1"]
        self.assertEqual(run.data.tags["trollm.archive_sha256"], self.digest)
        self.assertEqual(run.data.tags["trollm.summary_sha256"], worker.sha(protocol.canonical(self.evidence["summary"])))
        self.assertEqual(run.data.tags["trollm.main_sha256"], self.evidence["main"]["sha256"])
        self.assertEqual(run.data.tags["trollm.proxy_sha256"], self.evidence["proxy"]["sha256"])
        self.assertNotIn("private-example-run", repr(run.data.tags))
        self.assertEqual(run.data.metrics["execution.counts.modelCalls"], 0)
        self.assertNotIn("execution.model.firstSampledTokenMs.sum", run.data.metrics)
        self.proxy.assert_not_called()
        self.assertEqual(self.proxy.mock_calls, [])

    def test_changed_archive_conflicts_locally_and_on_existing_remote_run(self):
        self.assertEqual(self.publish(), ("completed", "run-1"))
        writes = list(self.client.writes)
        self.assertEqual(self.evidence["executionSha256"], self.alternative["executionSha256"])
        conflict = self.stage(self.alternative)
        self.assertEqual(worker.process(self.root, conflict, self.adapter), "blocked")
        self.assertEqual(worker.load(self.state / conflict.name, 4096)[0]["reasonCode"], "execution-conflict")
        with self.assertRaises(worker.ExecutionConflict):
            self.publish(self.alternative)
        with self.assertRaises(worker.ExecutionConflict):
            worker.publish_execution(self.state, worker.sha(protocol.canonical(self.evidence) + b"\n"),
                                     self.evidence, self.adapter)
        changed_destination = worker.Mlflow(self.client, "elsewhere", metric, "https://tracking.example", "workspace")
        with self.assertRaises(worker.ExecutionConflict):
            self.publish(adapter=changed_destination)
        with tempfile.TemporaryDirectory() as clean_state:
            # A destination with an already retained remote execution still
            # checks the exact archive pins when starting from new writer state.
            with self.assertRaises(worker.ExecutionConflict):
                worker.publish_execution(Path(clean_state), worker.sha(protocol.canonical(self.alternative)),
                                         self.alternative, self.adapter)
        self.assertEqual(self.client.writes, writes)

    def test_overlapping_archives_after_lost_create_use_one_intent(self):
        entered, release = Event(), Event()
        create = self.client.create_run

        def lose_create(*args, **kwargs):
            create(*args, **kwargs)
            self.client.visible = False
            entered.set()
            if not release.wait(5):
                raise AssertionError("parallel publish did not release")
            raise OSError("lost create response")

        conflict = self.stage(self.alternative)
        with patch.object(self.client, "create_run", side_effect=lose_create), ThreadPoolExecutor() as pool:
            future = pool.submit(self.publish)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.publish(self.alternative), ("busy", None))
                self.assertEqual(worker.process(self.root, conflict, self.adapter), "busy")
            finally:
                release.set()
            self.assertEqual(future.result(5), ("fenced", None))
        self.assertEqual(self.publish(), ("fenced", None))
        with self.assertRaises(worker.ExecutionConflict):
            self.publish(self.alternative)
        self.assertEqual(self.client.writes, [("create", "run-1")])
        self.client.visible = True
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertEqual([op for op, _ in self.client.writes].count("create"), 1)

    def test_lost_metric_ack_requires_positive_history(self):
        log = self.client.log_batch
        submitted = []

        def lose_batch(remote_id, *, metrics, synchronous):
            submitted.extend(metrics)
            raise OSError("lost batch response")

        with patch.object(self.client, "log_batch", side_effect=lose_batch) as write:
            self.assertEqual(self.publish(), ("fenced", "run-1"))
            self.assertEqual(self.publish(), ("fenced", "run-1"))
            write.assert_called_once()
        self.assertEqual(self.client.writes, [("create", "run-1")])
        log("run-1", metrics=submitted, synchronous=True)
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertTrue(all(len(history) == 1 for history in self.client.history.values()))
        self.assertGreaterEqual(len(self.client.history), len(submitted))

    def test_lost_finish_uses_readback_without_repeating_termination(self):
        finish = self.client.set_terminated
        with patch.object(self.client, "set_terminated", side_effect=OSError("lost finish response")) as stop:
            self.assertEqual(self.publish(), ("fenced", "run-1"))
            self.assertEqual(self.publish(), ("fenced", "run-1"))
            stop.assert_called_once()
        finish("run-1", "FINISHED")
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertEqual([op for op, _ in self.client.writes].count("finish"), 1)

    def test_lock_binding_fences_alternate_archive_after_loss_of_queue_writer_state(self):
        queued = self.stage(self.evidence)
        self.assertEqual(worker.process(self.root, queued, self.adapter), "completed")
        writes = list(self.client.writes)
        ledger = self.state / f"execution-{self.evidence['executionSha256']}.json"
        lock = ledger.with_suffix(".lock")
        state, _ = worker.load(ledger, execution_metrics.MAX_BYTES)
        self.assertEqual(lock.read_bytes(), f"{self.digest} {state['requestSha256']}\n".encode())
        ledger.unlink()
        self.client.visible = False
        searches = list(self.client.searches)
        with self.assertRaisesRegex(worker.ExecutionConflict, "different archive"):
            self.publish(self.alternative)
        self.assertEqual(self.client.searches, searches)
        self.assertEqual(self.publish(), ("fenced", "run-1"))
        with patch.object(self.client, "search_runs", side_effect=OSError("lost lookup response")):
            self.assertEqual(self.publish(), ("fenced", "run-1"))
        self.assertEqual(worker.process(self.root, queued, self.adapter), "fenced")
        self.assertEqual(worker.load(self.state / queued.name, 4096)[0]["remoteId"], "run-1")
        self.client.visible = True
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertTrue(ledger.is_file())
        self.assertEqual(self.client.writes, writes)

    def test_legacy_empty_lock_and_retained_queue_receipt_still_fence(self):
        queued = self.stage(self.evidence)
        self.assertEqual(worker.process(self.root, queued, self.adapter), "completed")
        writes = list(self.client.writes)
        ledger = self.state / f"execution-{self.evidence['executionSha256']}.json"
        ledger.unlink()
        ledger.with_suffix(".lock").write_bytes(b"")
        self.client.visible = False
        with self.assertRaisesRegex(worker.ExecutionConflict, "shared execution state is missing"):
            self.publish()
        self.assertEqual(worker.process(self.root, queued, self.adapter), "fenced")
        self.assertEqual(self.client.writes, writes)

    def test_lock_only_recovery_never_repairs_incomplete_readback(self):
        with patch.object(self.client, "log_batch", side_effect=OSError("lost response")):
            self.assertEqual(self.publish(), ("fenced", "run-1"))
        ledger = self.state / f"execution-{self.evidence['executionSha256']}.json"
        ledger.unlink()
        writes = list(self.client.writes)
        self.assertEqual(self.publish(), ("fenced", "run-1"))
        with self.assertRaisesRegex(worker.ExecutionConflict, "different archive"):
            self.publish(self.alternative)
        shifted = worker.Mlflow(self.client, "elsewhere", metric, "https://tracking.example", "workspace")
        with self.assertRaisesRegex(worker.ExecutionConflict, "different destination"):
            self.publish(adapter=shifted)
        self.assertFalse(ledger.exists())
        self.assertEqual(self.client.writes, writes)

    def test_execution_lock_rejects_nonprivate_or_malformed_binding(self):
        lock = self.state / f"execution-{self.evidence['executionSha256']}.lock"
        lock.write_bytes(b"invalid pin")
        lock.chmod(0o644)
        with self.assertRaisesRegex(protocol.EvidenceError, "Invalid delivery lock"):
            self.publish()
        lock.chmod(0o600)
        with self.assertRaisesRegex(protocol.EvidenceError, "Invalid execution lock binding"):
            self.publish()
        self.assertEqual(self.client.writes, [])

    def test_adopts_finished_exact_run_and_repairs_only_unambiguous_missing_metrics(self):
        intent = {"target": "mlflow", "includeReviewedContent": False}
        payload = self.adapter.prepare(self.digest, intent, self.evidence)
        self.adapter.create(self.digest, payload)
        first_key, first_value = next(iter(payload["metrics"].items()))
        self.client.log_batch("run-1", metrics=[metric(first_key, first_value, 0, 0)], synchronous=True)
        self.client.set_terminated("run-1", "FINISHED")
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertEqual(len(self.client.history["run-1", first_key]), 1)
        self.assertEqual(len(self.client.history), len(payload["metrics"]))
        self.assertEqual([op for op, _ in self.client.writes].count("finish"), 1)

    def test_latest_value_cannot_disguise_changed_or_duplicate_history(self):
        queued = self.stage(self.evidence)
        self.assertEqual(worker.process(self.root, queued, self.adapter), "completed")
        writes = list(self.client.writes)
        key = next(iter(self.client.runs["run-1"].data.metrics))
        series = self.client.history["run-1", key]
        original = series[0]
        for bad in ([original, original], [metric(key, original.value, 0, 1)],
                    [metric(key, original.value + 1, 0, 0)], [],
                    [metric(key, original.value, 1, 0)]):
            with self.subTest(bad=bad):
                series[:] = bad
                with self.assertRaises(worker.ExecutionConflict):
                    self.publish()
                self.assertEqual(self.client.writes, writes)
        self.assertEqual(worker.process(self.root, queued, self.adapter), "fenced")
        series[:] = [original]
        self.client.runs["run-1"].data.metrics["extra.unreviewed"] = 0
        with self.assertRaises(worker.ExecutionConflict):
            self.publish()
        self.assertEqual(self.client.writes, writes)

    def test_active_model_context_is_rejected_before_writes(self):
        env = {key: value for key, value in os.environ.items()
               if key not in ("MLFLOW_ACTIVE_MODEL_ID", "_MLFLOW_ACTIVE_MODEL_ID")}
        for key in ("MLFLOW_ACTIVE_MODEL_ID", "_MLFLOW_ACTIVE_MODEL_ID"):
            with self.subTest(key=key), patch.dict(os.environ, env | {key: "private-model"}, clear=True), \
                    self.assertRaises(worker.ExecutionContextError):
                self.publish()
        with patch.dict(os.environ, env, clear=True), \
                patch.dict(sys.modules, {"mlflow": SimpleNamespace(get_active_model_id=lambda: "private-model")}), \
                self.assertRaises(worker.ExecutionContextError):
            self.publish()
        self.assertEqual(self.client.searches, [])
        self.assertEqual(self.client.writes, [])

    def test_active_model_context_changed_after_lookup_prevents_creation(self):
        search = self.client.search_runs
        active = Mock(return_value=None)

        def switch_model(*args, **kwargs):
            active.return_value = "private-model"
            return search(*args, **kwargs)

        with patch.object(self.client, "search_runs", side_effect=switch_model), \
                patch.dict(sys.modules, {"mlflow": SimpleNamespace(get_active_model_id=active)}), \
                self.assertRaises(worker.ExecutionContextError):
            self.publish()
        self.assertEqual(self.client.writes, [])
        self.assertFalse(list(self.state.glob("*.json")))

    def test_workspace_drift_at_lookup_and_before_create_prevents_writes(self):
        current = Mock(return_value="other-workspace")
        self.adapter.request_workspace = current
        with patch.object(self.client, "get_experiment_by_name") as experiment, \
                self.assertRaisesRegex(worker.ExecutionContextError, "workspace context differs"):
            self.publish()
        experiment.assert_not_called()
        current.return_value = "workspace"
        search = self.client.search_runs

        def drift(*args, **kwargs):
            current.return_value = None
            return search(*args, **kwargs)

        with patch.object(self.client, "search_runs", side_effect=drift), \
                self.assertRaisesRegex(worker.ExecutionContextError, "workspace context differs"):
            self.publish()
        self.assertEqual(self.client.writes, [])
        self.assertFalse(list(self.state.glob("*.json")))
        current.return_value = "workspace"
        self.assertEqual(self.publish(), ("completed", "run-1"))

    def test_workspace_drift_before_history_and_log_batch_prevents_further_writes(self):
        current = Mock(return_value="workspace")
        self.adapter.request_workspace = current
        get_run = self.client.get_run

        def drift_after_get_run(run_id):
            current.return_value = "other-workspace"
            return get_run(run_id)

        with patch.object(self.client, "get_run", side_effect=drift_after_get_run), \
                patch.object(self.client, "get_metric_history") as history, \
                self.assertRaisesRegex(worker.ExecutionContextError, "workspace context differs"):
            self.publish()
        history.assert_not_called()
        self.assertEqual(self.client.writes, [("create", "run-1")])
        current.return_value = "workspace"

        def drift_building_batch(*args):
            current.return_value = "other-workspace"
            return metric(*args)

        self.adapter.metric = drift_building_batch
        with self.assertRaisesRegex(worker.ExecutionContextError, "workspace context differs"):
            self.publish()
        self.assertEqual(self.client.writes, [("create", "run-1")])

    def test_workspace_drift_after_finish_intent_prevents_termination(self):
        current = Mock(return_value="workspace")
        self.adapter.request_workspace = current
        save = worker.atomic_json

        def drift_after_finish_intent(path, value):
            save(path, value)
            if value.get("finishStarted"):
                current.return_value = "other-workspace"

        with patch.object(worker, "atomic_json", side_effect=drift_after_finish_intent), \
                self.assertRaisesRegex(worker.ExecutionContextError, "workspace context differs"):
            self.publish()
        self.assertTrue(self.client.history)
        self.assertNotIn(("finish", "run-1"), self.client.writes)

    def test_exact_history_requires_unassociated_metrics_in_the_matching_run(self):
        self.assertEqual(self.publish(), ("completed", "run-1"))
        writes = list(self.client.writes)
        key = next(iter(self.client.runs["run-1"].data.metrics))
        series = self.client.history["run-1", key]
        original = series[0]
        for dimensions in ({"model_id": "model-1"}, {"dataset_name": "dataset"}, {"dataset_digest": "digest"},
                           {"run_id": "another-run"}):
            with self.subTest(dimensions=dimensions):
                series[0] = metric(key, original.value, 0, 0, **dimensions)
                with self.assertRaises(worker.ExecutionConflict):
                    self.publish()
        series[0] = metric(key, original.value, 0, 0, run_id="run-1")
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertEqual(self.client.writes, writes)

    def test_adopted_observations_fence_disappeared_metrics_and_rewound_status(self):
        payload = self.adapter.prepare(self.digest, {"target": "mlflow", "includeReviewedContent": False}, self.evidence)
        self.adapter.create(self.digest, payload)
        self.client.log_batch("run-1", metrics=[metric(k, v, 0, 0) for k, v in payload["metrics"].items()],
                              synchronous=True)
        self.client.set_terminated("run-1", "FINISHED")
        self.assertEqual(self.publish(), ("completed", "run-1"))
        writes = list(self.client.writes)
        key = next(iter(payload["metrics"]))
        history = self.client.history.pop(("run-1", key))
        run = self.client.runs["run-1"]
        value = run.data.metrics.pop(key)
        with self.assertRaisesRegex(worker.ExecutionConflict, "previously verified"):
            self.publish()
        run.data.metrics[key] = value
        self.client.history["run-1", key] = history
        run.info.status = "RUNNING"
        with self.assertRaisesRegex(worker.ExecutionConflict, "previously finished"):
            self.publish()
        self.assertEqual(self.client.writes, writes)

    def test_bound_run_requires_unique_positive_execution_lookup(self):
        self.assertEqual(self.publish(), ("completed", "run-1"))
        writes = list(self.client.writes)
        first = self.client.runs["run-1"]
        second = SimpleNamespace(info=SimpleNamespace(run_id="run-2"))
        with patch.object(self.client, "get_run") as lookup:
            with patch.object(self.client, "search_runs", return_value=[]):
                self.assertEqual(self.publish(), ("fenced", "run-1"))
            for matches in ([second], [first, second]):
                with self.subTest(matches=matches), patch.object(self.client, "search_runs", return_value=matches), \
                        self.assertRaises(worker.ExecutionConflict):
                    self.publish()
            lookup.assert_not_called()
        self.assertEqual(self.publish(), ("completed", "run-1"))
        self.assertEqual(self.client.writes, writes)

    def test_rejects_artifact_and_evalhub_queue_intents_before_adapter_access(self):
        for target, content in (("mlflow", True), ("evalhub", False), ("evalhub-recorded", False)):
            with self.subTest(target=target):
                remote = Mock()
                queued = self.stage(self.evidence, target, content)
                self.assertEqual(worker.process(self.root, queued, remote), "blocked")
                self.assertEqual(remote.mock_calls, [])

    def test_unsafe_or_wrong_archive_never_reaches_the_receipt(self):
        path = self.root / "archive.json"
        argv = ["submit.py", "--receiver", "https://receiver.example", "store", str(path), "--execution-metrics-only"]
        evidence = {**self.evidence, "private": "prompt"}
        for raw in (protocol.canonical(evidence), b'{"format":"different"}',
                    protocol.canonical(self.evidence) + b" " * execution_metrics.MAX_BYTES):
            path.write_bytes(raw)
            with patch.object(sys, "argv", argv), patch.object(submit, "bearer") as token, \
                    patch.object(submit, "receipt") as receipt, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    submit.main()
                token.assert_not_called()
                receipt.assert_not_called()
            direct_argv = ["publish_execution.py", str(path), "--state-dir", str(self.state)]
            with patch.object(sys, "argv", direct_argv), patch.object(worker, "mlflow_from_environment") as adapter, \
                    redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    publish_execution.main()
                adapter.assert_not_called()
        raw = protocol.canonical(self.evidence) + b"\n"
        path.write_bytes(raw)
        digest = worker.sha(raw)
        with patch.object(sys, "argv", argv), patch.object(submit, "bearer", return_value="token"), \
                patch.object(submit, "receipt", return_value={"status": "stored", "sha256": digest}) as receipt, \
                redirect_stdout(io.StringIO()):
            submit.main()
        self.assertIn(raw, receipt.call_args.args)


if __name__ == "__main__":
    unittest.main()
