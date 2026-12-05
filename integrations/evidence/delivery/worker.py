#!/usr/bin/env python3
"""Deliver explicitly queued diagnostic evidence to operator-configured services."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import os
import logging
from pathlib import Path
import re
import ssl
import stat
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener

EVIDENCE_DIR = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EVIDENCE_DIR), str(EVIDENCE_DIR / "evalhub")]
import protocol

import case_results
import execution_metrics
import frozen_metrics
import genie_profile
import hardware_profile
import model_check
import phase_metrics
from recorded_contract import provider_spec_sha256
from recorded_job import EVALHUB_ID, PVC_NAME, job_request, verify_job_config

MAX_EVIDENCE = 16 * 1024 * 1024
QUEUE_NAME = re.compile(r"([a-f0-9]{64})\.(mlflow|mlflow-content|evalhub|evalhub-recorded)\.json", re.ASCII)
SAFE_NAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,126}[a-z0-9])?", re.ASCII)
REMOTE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}", re.ASCII)
EVALHUB_OPERATIONS = frozenset(("lookup", "create", "readback", "provider"))
EVALHUB_RECORDED = "evalhub-recorded"
EVALHUB_RECORDED_FORMAT = "trollm.evalhub-recorded-handoffs.v1"
EVALHUB_RECORDED_MAX_CASES = 16
CALL_METRICS = ("ms", "tokensIn", "tokensOut")
PHASE_METRICS = ("weightVerifyMs", "loadMs", "preparationWaitMs", "prepareMs", "prefillMs", "generationMs")


def load(path, maximum):
    with protocol.local_file(path, maximum) as stream:
        data = stream.read(maximum + 1)
    protocol.require(len(data) <= maximum, "Document exceeds bound.")
    return protocol.document(data), data


def sha(data):
    return hashlib.sha256(data).hexdigest()


def valid_http_status(status):
    return type(status) is int and 100 <= status <= 599


class EvalHubHttpError(RuntimeError):
    def __init__(self, operation, status):
        super().__init__("Unexpected EvalHub HTTP response.")
        self.operation, self.status = operation, status


def http_evidence_path(state_path):
    return state_path.with_suffix(".http-evidence")


def read_http_evidence(state_path):
    try:
        evidence, _ = load(http_evidence_path(state_path), 512)
    except FileNotFoundError:
        return None
    protocol.fields(evidence, ("intentSha256", "requestSha256", "historicalHttpFailures"))
    failures = evidence["historicalHttpFailures"]
    protocol.require(protocol.is_digest(evidence["intentSha256"]) and protocol.is_digest(evidence["requestSha256"])
                     and isinstance(failures, dict) and failures.keys() <= EVALHUB_OPERATIONS
                     and bool(failures) and all(map(valid_http_status, failures.values())),
                     "Invalid EvalHub HTTP evidence.")
    return evidence


def record_http_evidence(state_path, intent_sha, request_sha, error):
    try:
        previous = read_http_evidence(state_path)
        failures = {}
        if previous is not None:
            protocol.require(previous["intentSha256"] == intent_sha, "EvalHub HTTP evidence intent differs.")
            if previous["requestSha256"] == request_sha:
                failures = previous["historicalHttpFailures"]
            else:
                # A preflight retry can prepare a different request before any
                # create. Keep a recorded create tied to its original request.
                protocol.require("create" not in previous["historicalHttpFailures"],
                                 "EvalHub HTTP evidence request differs.")
        if error.operation == "create":
            failures.setdefault("create", error.status)
        else:
            failures[error.operation] = error.status
        atomic_json(http_evidence_path(state_path), {"intentSha256": intent_sha, "requestSha256": request_sha,
                                                    "historicalHttpFailures": failures})
    except (OSError, ValueError, RecursionError):
        # Evidence is ancillary. The v1 state still governs every retry.
        pass


def evalhub_http_evidence(root, digest, mode="evalhub"):
    protocol.require(mode in ("evalhub", EVALHUB_RECORDED), "Unknown EvalHub delivery mode.")
    name = f"{digest}.{mode}.json"
    state_path = root / "state" / name
    # A missing side receipt is normal, including for legacy deliveries.
    evidence = read_http_evidence(state_path)
    if evidence is None:
        return {}
    intent = intent_for(root / "queue" / name, digest, mode)
    intent_sha = sha(protocol.canonical(intent))
    protocol.require(evidence["intentSha256"] == intent_sha, "EvalHub HTTP evidence intent differs.")
    try:
        state, _ = load(state_path, 4096)
    except FileNotFoundError:
        state = None
    request_sha = None
    if state is not None:
        protocol.require(state.get("format") == "trollm.delivery-state.v1"
                         and state.get("intentSha256") == intent_sha and "requestSha256" in state,
                         "Invalid EvalHub delivery state.")
        request_sha = state["requestSha256"]
        phase = state.get("state")
        protocol.require((phase in ("blocked", "error") and request_sha is None)
                         or (phase in ("creating", "fenced", "accepted", "completed") and protocol.is_digest(request_sha)),
                         "Invalid EvalHub delivery request binding.")
    if request_sha is None:
        protocol.require("create" not in evidence["historicalHttpFailures"], "Missing EvalHub request binding.")
    else:
        protocol.require(request_sha == evidence["requestSha256"], "EvalHub HTTP evidence request differs.")
    return evidence


def sync_directory(path):
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def atomic_json(path, value):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".receipt-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(protocol.canonical(value) + b"\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def exclusive_file(path, *, owner_private=False):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        metadata = os.fstat(fd)
        protocol.require(stat.S_ISREG(metadata.st_mode) and (not owner_private or
                         (metadata.st_uid == os.geteuid() and not (metadata.st_mode & 0o077) and metadata.st_nlink == 1)),
                         "Invalid delivery lock.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        os.close(fd)


@contextmanager
def exclusive(path):
    with exclusive_file(path) as fd:
        yield fd is not None


def intent_for(path, digest, mode):
    target = mode.removesuffix("-content")
    intent, _ = load(path, 4096)
    protocol.fields(intent, ("format", "sha256", "target", "includeReviewedContent"))
    protocol.require(intent["format"] == "trollm.delivery-intent.v1" and intent["sha256"] == digest
                     and intent["target"] == target and type(intent["includeReviewedContent"]) is bool
                     and intent["includeReviewedContent"] == (mode == "mlflow-content"), "Invalid delivery intent.")
    return intent


def require_phase_metrics_intent(intent):
    protocol.require(intent.get("target") == "mlflow" and intent.get("includeReviewedContent") is False,
                     "Phase metrics require numeric MLflow delivery.")


def require_frozen_metrics_intent(intent):
    protocol.require(intent.get("target") == "mlflow" and intent.get("includeReviewedContent") is False,
                     "Frozen session metrics require numeric MLflow delivery.")


def metrics_and_pins(evidence):
    if evidence.get("format") == execution_metrics.FORMAT:
        return execution_metrics.metrics_and_pins(evidence)
    if evidence.get("format") == frozen_metrics.FORMAT:
        return frozen_metrics.metrics_and_pins(evidence)
    if evidence.get("format") == phase_metrics.FORMAT:
        return phase_metrics.metrics_and_pins(evidence)
    if evidence.get("format") == "trollm.genie-device-profile.v1":
        checked = genie_profile.verify_normalized(evidence)
        tags = {
            "trollm.measurement_source": "genie-htp-config",
            "trollm.vendor_profile_sha256": checked["provenance"]["sha256"]["profile"],
            "trollm.compiled_model_sha256": checked["provenance"]["sha256"]["compiledModel"],
            "trollm.qairt_version": checked["provenance"]["runtime"]["qairtVersion"],
        }
        metrics = {"genie_context_tokens": checked["contextTokens"]}
        for name, metric in checked["observed"]["metrics"].items():
            key = "genie_" + name.replace("-", "_")
            metrics[key] = metric["value"]
            tags[f"trollm.unit.{key}"] = metric["unit"]
        return tags, metrics
    if evidence.get("format") == case_results.FORMAT:
        pack, records = case_results.checked(evidence)
        summary = protocol.report(pack, records)["semanticQuality"]
        tags = {"trollm.case_pack_sha256": evidence["casePackSha256"]}
        metrics = {"reviewed_cases": summary["labelledCases"], "observations": len(records)}
        for candidate, coverage in summary["candidates"].items():
            prefix = "candidate_" + sha(candidate.encode("utf-8")) + "_"
            for key in ("attempted", "answered", "timeout", "error", "correct", "distinctCases",
                        "casesWithoutSemanticOutcome", "correctPercent"):
                metrics[prefix + key] = coverage[key]
        cases = {case["id"]: case for case in pack["cases"]}
        for record in records:
            if record["axis"] != "semanticQuality":
                continue
            trial = record["trial"]
            case = cases[trial["caseId"]]
            correct = record["data"]["outcome"] == "response" and record["data"]["response"] == case["reference"]
            metrics["trial_" + sha(trial["id"].encode("utf-8")) + "_exact"] = int(correct)
        return tags, metrics
    protocol.require(evidence.get("format") == "trollm.android-diagnostic.v1", "Unsupported evidence projection.")
    protocol.require(protocol.is_digest(evidence.get("flowSha256")), "Missing flow digest.")
    calls, samples, models = (evidence.get(name) for name in ("modelCalls", "deviceSamples", "models"))
    for values, maximum in ((calls, 128), (samples, 300), (models, 128)):
        protocol.require(isinstance(values, list) and len(values) <= maximum
                         and all(isinstance(row, dict) for row in values), "Invalid diagnostic projection.")
    model_pins = sorted({model.get("modelSha256") for model in models
                         if protocol.is_digest(model.get("modelSha256"))})
    tags = {"trollm.flow_sha256": evidence["flowSha256"]}
    for index, digest in enumerate(model_pins, 1):
        tags[f"trollm.model_{index}_sha256"] = digest
    metrics = {"model_calls": len(calls), "device_samples": len(samples)}
    metrics.update(hardware_profile.mlflow_metrics(evidence))
    check_report = model_check.checked(evidence)
    if check_report is not None:
        tags["trollm.model_check_archive_sha256"] = check_report["archiveSha256"]
        tags["trollm.model_check_references_sha256"] = check_report["referencesSha256"]
        metrics["model_check_planned_trials"] = len(check_report["trials"])
        metrics["model_check_distinct_cases"] = len(check_report["retainedByCase"])
        for name, count in check_report["outcomes"].items():
            metrics["model_check_" + name] = count
    elif protocol.is_digest(evidence.get("casePackSha256")):
        tags["trollm.case_pack_sha256"] = evidence["casePackSha256"]
        ids = evidence.get("evaluationCaseIds")
        protocol.require(isinstance(ids, list) and 0 < len(ids) <= 32
                         and all(isinstance(case, str) for case in ids) and len(set(ids)) == len(ids),
                         "Missing reviewed case inventory.")
        allowed = set(ids)
        metrics["reviewed_cases"] = len(allowed)
        case_trials = [call for call in calls if isinstance(call.get("caseId"), str) and call["caseId"] in allowed]
        for outcome in ("response", "timeout", "error"):
            metrics[f"case_{outcome}_calls"] = sum(call.get("trialOutcome") == outcome for call in case_trials)
        metrics["reviewed_cases_seen"] = len({call["caseId"] for call in case_trials})
    pss = [sample["processPssKiB"] for sample in samples if protocol.uint(sample.get("processPssKiB"), 32)
           and sample["processPssKiB"] > 0]
    if pss:
        metrics["max_sampled_process_pss_kib"] = max(pss)
    thermal = [sample["thermalStatus"] for sample in samples if protocol.uint(sample.get("thermalStatus"), 3)
               and sample["thermalStatus"] <= 6]
    if thermal:
        metrics["max_sampled_android_thermal_status"] = max(thermal)
    for key in ("workerElapsedMs", "omittedReceipts", "omittedContentCalls", "omittedDeviceSamples"):
        if protocol.uint(evidence.get(key), 53):
            metrics[key] = evidence[key]
    last_seq = 0
    for call in calls:
        seq = call.get("seq")
        protocol.require(protocol.uint(seq) and seq > last_seq, "Invalid diagnostic event order.")
        last_seq = seq
        timing = call.get("diagnostics")
        io = call.get("modelIo")
        buckets = [(call, CALL_METRICS), (timing, PHASE_METRICS), (io, ("firstSampledTokenMs",))]
        for values, keys in buckets:
            if isinstance(values, dict):
                for key in keys:
                    if protocol.uint(values.get(key), 53):
                        metrics[f"call_{seq}_{key}"] = values[key]
    return tags, metrics


def https_endpoint(value):
    parts = urlsplit(value)
    protocol.require(0 < len(value) <= 2048 and not any(c.isspace() for c in value)
                     and parts.scheme == "https" and parts.hostname
                     and parts.username is None and parts.password is None
                     and not parts.query and not parts.fragment, "Invalid HTTPS service origin.")
    return value.rstrip("/")


def tracking_artifact_path(uri):
    parts = urlsplit(uri)
    path = parts.path
    protocol.require(parts.scheme == "mlflow-artifacts" and not parts.netloc and not parts.query and not parts.fragment
                     and re.fullmatch(r"/[A-Za-z0-9._/-]*", path)
                     and "//" not in path and not {".", ".."}.intersection(path.split("/")),
                     "Reviewed content requires a same-origin MLflow tracking artifact proxy.")
    return path


class ExecutionConflict(RuntimeError):
    """The destination, pins, or retained metric histories differ."""


class ExecutionContextError(RuntimeError):
    """The SDK would attach unrelated model context to run-level measurements."""


def require_execution_context():
    # The pinned SDK stamps log_batch with the fluent model in this thread.
    # Check both env spellings too, including changes after SDK import.
    get_active_model_id = getattr(sys.modules.get("mlflow"), "get_active_model_id", None)
    if (os.environ.get("MLFLOW_ACTIVE_MODEL_ID") or os.environ.get("_MLFLOW_ACTIVE_MODEL_ID")
            or (get_active_model_id is not None and get_active_model_id())):
        raise ExecutionContextError("Use an MLflow process with no active model context.")


class TargetUnavailable(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class TrackingArtifactProxy:
    """Transfer the one reviewed artifact through the configured HTTPS tracking origin."""

    def __init__(self, uri, workspace, token, ca_file=None):
        endpoint = https_endpoint(uri)
        path = urlsplit(endpoint).path
        protocol.require(not path or (re.fullmatch(r"/[A-Za-z0-9._/-]*", path) and "//" not in path
                         and not {".", ".."}.intersection(path.split("/"))), "Invalid tracking path prefix.")
        protocol.require(re.fullmatch(r"[A-Za-z0-9./_~+-]+={0,4}", token or "") is not None
                         and len(token) <= 8192, "Invalid tracking bearer token.")
        self.endpoint = endpoint + "/api/2.0/mlflow-artifacts/artifacts"
        self.headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": "identity"}
        if workspace:
            self.headers["X-MLFLOW-WORKSPACE"] = workspace
        context = ssl.create_default_context(cafile=ca_file)
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))

    def transfer(self, run_path, data=None, *, name="reviewed-diagnostic.json", limit=MAX_EVIDENCE):
        protocol.require(0 < limit <= MAX_EVIDENCE and
                         (name in ("reviewed-diagnostic.json", "manifest.json") or
                          re.fullmatch(r"(?:receipts|requests|main|proxy)-[0-9]{3}\.jsonl", name)),
                         "Unsupported reviewed artifact name or size limit.")
        run_path = tracking_artifact_path("mlflow-artifacts:" + run_path).rstrip("/")
        url = self.endpoint + run_path + "/" + name
        headers = self.headers.copy()
        if data is not None:
            protocol.require(0 < len(data) <= limit, "Reviewed artifact exceeds its bound.")
            headers["Content-Type"] = "application/x-ndjson" if name.endswith(".jsonl") else "application/json"
        request = Request(url, data=data, headers=headers, method="GET" if data is None else "PUT")
        try:
            with self.opener.open(request, timeout=15) as response:
                if data is not None:
                    protocol.require(response.status in (200, 201, 204), "Unexpected artifact acknowledgement.")
                    return None
                protocol.require(response.status == 200 and response.headers.get("Content-Encoding", "identity") == "identity",
                                 "Unexpected artifact readback.")
                body = response.read(limit + 1)
                protocol.require(len(body) <= limit, "Artifact readback exceeds its byte bound.")
                return body
        except HTTPError as error:
            try:
                if data is None and error.code == 404:
                    return None
                raise TargetUnavailable("Artifact transfer could not be verified.") from None
            finally:
                error.close()


class Mlflow:
    def __init__(self, client, experiment, metric, uri, workspace, artifact_root="mlflow-artifacts:/", proxy=None,
                 request_workspace=None):
        # An embedding may have imported the SDK before supplying its client.
        # MLflow also checks this setting on each instrumented operation.
        os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
        self.client, self.metric, self.uri, self.workspace = client, metric, uri, workspace
        self.experiment_name, self.experiment = experiment, None
        self.artifact_root = tracking_artifact_path(artifact_root)
        self.proxy = proxy
        self.request_workspace = request_workspace

    def require_execution_target(self):
        require_execution_context()
        if self.request_workspace is not None and self.request_workspace() != self.workspace:
            raise ExecutionContextError("MLflow workspace context differs from the configured destination.")

    def prepare(self, key, intent, evidence):
        execution = evidence.get("format") == execution_metrics.FORMAT
        if execution:
            self.require_execution_target()
            protocol.require(intent.get("target") == "mlflow" and intent.get("includeReviewedContent") is False,
                             "Execution metrics require numeric MLflow delivery.")
        if evidence.get("format") == phase_metrics.FORMAT:
            require_phase_metrics_intent(intent)
        if evidence.get("format") == frozen_metrics.FORMAT:
            require_frozen_metrics_intent(intent)
        tags, metrics = metrics_and_pins(evidence)
        if intent["includeReviewedContent"]:
            protocol.require(evidence.get("level") == "content" and isinstance(evidence.get("journals"), dict),
                             "Reviewed content is unavailable.")
        if self.experiment is None:
            if execution:
                self.require_execution_target()
            value = self.client.get_experiment_by_name(self.experiment_name)
            if value is None or value.lifecycle_stage != "active":
                raise TargetUnavailable("MLflow experiment unavailable.")
            self.experiment = value.experiment_id
        delivery_id = key + (".content" if intent["includeReviewedContent"] else ".metrics")
        if execution:
            delivery_id = evidence["executionSha256"] + ".execution"
            tags["trollm.archive_sha256"] = key
            tags["trollm.summary_sha256"] = sha(protocol.canonical(evidence["summary"]))
        tags |= {"trollm.delivery_id": delivery_id, "trollm.reviewed_content": str(intent["includeReviewedContent"]).lower()}
        return {"uri": self.uri, "workspace": self.workspace, "experiment": self.experiment,
                "tags": tags, "metrics": metrics, "includeReviewedContent": intent["includeReviewedContent"],
                "approvedArtifactRoot": self.artifact_root if intent["includeReviewedContent"] else None}

    def find(self, key, payload):
        tags = payload["tags"]
        tag = "trollm.delivery_id"
        if "trollm.execution_sha256" in tags:
            self.require_execution_target()
            tag = "trollm.execution_sha256"
        matches = self.client.search_runs([self.experiment], filter_string=f"tags.`{tag}` = '{tags[tag]}'",
                                          max_results=2, run_view_type=3)
        if len(matches) > 1 or getattr(matches, "token", None):
            if tag == "trollm.execution_sha256":
                raise ExecutionConflict("Duplicate MLflow execution identity.")
            raise protocol.EvidenceError("Duplicate MLflow deliveries.")
        if matches:
            return matches[0].info.run_id
        return None

    def create(self, key, payload):
        if "trollm.execution_sha256" in payload["tags"]:
            self.require_execution_target()
        return self.client.create_run(self.experiment, tags=payload["tags"], run_name=f"trollm-{payload['tags']['trollm.delivery_id']}").info.run_id

    def complete(self, key, payload, remote_id, data, mark_artifact_write):
        run = self.client.get_run(remote_id)
        protocol.require(run.info.experiment_id == self.experiment and run.info.lifecycle_stage == "active"
                         and all(run.data.tags.get(k) == v for k, v in payload["tags"].items()),
                         "MLflow delivery identity differs.")
        expected, existing = payload["metrics"], run.data.metrics
        protocol.require(all(k not in existing or existing[k] == v for k, v in expected.items()),
                         "MLflow metrics conflict with the selected evidence.")
        missing = [(k, v) for k, v in expected.items() if k not in existing]
        for index in range(0, len(missing), 100):
            rows = [self.metric(k, v, 0, 0) for k, v in missing[index:index + 100]]
            # A previously finished run can still need reconciliation. Wait
            # for this write before readback or a later retry can enqueue it twice.
            self.client.log_batch(remote_id, metrics=rows, synchronous=True)
        if payload["includeReviewedContent"]:
            run_root = tracking_artifact_path(run.info.artifact_uri)
            approved = payload["approvedArtifactRoot"].rstrip("/")
            protocol.require(run_root == approved or run_root.startswith(approved + "/"),
                             "Run artifact location is outside the approved tracking proxy root.")
            prior_tag = run.data.tags.get("trollm.reviewed_artifact")
            protocol.require(prior_tag in (None, key), "Prior artifact tag conflicts with selected bytes.")
            if self.proxy is None:
                raise TargetUnavailable("Tracking artifact transport is unavailable.")
            observed = self.proxy.transfer(run_root)
            if observed is None:
                protocol.require(prior_tag is None, "Reviewed artifact vanished despite prior verification.")
                mark_artifact_write()
                self.proxy.transfer(run_root, data)
                observed = self.proxy.transfer(run_root)
            protocol.require(observed is not None and sha(observed) == key, "MLflow artifact readback differs.")
            if prior_tag is None:
                self.client.set_tag(remote_id, "trollm.reviewed_artifact", key, synchronous=True)
        if run.info.status != "FINISHED":
            self.client.set_terminated(remote_id, "FINISHED")
        verified = self.client.get_run(remote_id)
        protocol.require(verified.info.status == "FINISHED"
                         and all(verified.data.metrics.get(k) == v for k, v in expected.items())
                         and (not payload["includeReviewedContent"] or verified.data.tags.get("trollm.reviewed_artifact") == key),
                         "MLflow delivery readback incomplete.")

    def execution_readback(self, payload, remote_id):
        self.require_execution_target()
        run = self.client.get_run(remote_id)
        tags, expected_tags = run.data.tags, payload["tags"]
        if (run.info.run_id != remote_id or run.info.experiment_id != payload["experiment"]
                or run.info.lifecycle_stage != "active" or run.info.status not in ("RUNNING", "FINISHED")
                or any(tags.get(k) != v for k, v in expected_tags.items())
                or any(tags.get(k) != expected_tags.get(k) for k in ("trollm.proxy_sha256", "trollm.flow_sha256"))
                or "trollm.reviewed_artifact" in tags):
            raise ExecutionConflict("MLflow execution pins differ.")
        expected, latest = payload["metrics"], run.data.metrics
        if not latest.keys() <= expected.keys():
            raise ExecutionConflict("Unexpected MLflow execution metric.")
        missing = []
        for key, value in expected.items():
            self.require_execution_target()
            history = self.client.get_metric_history(remote_id, key)
            if getattr(history, "token", None):
                raise ExecutionConflict("MLflow execution metric history differs.")
            if len(history) == 0 and key not in latest:
                missing.append(key)
                continue
            if len(history) != 1:
                raise ExecutionConflict("MLflow execution metric history differs.")
            row = history[0]
            if (latest.get(key) != value or row.key != key or row.step != 0 or row.timestamp != 0 or row.value != value
                    or any(getattr(row, field, None) is not None for field in ("model_id", "dataset_name", "dataset_digest"))
                    or getattr(row, "run_id", None) not in (None, remote_id)):
                raise ExecutionConflict("MLflow execution metric history differs.")
        return run.info.status, missing


def publish_execution(state_dir, digest, evidence, adapter, *, prior_request=None, prior_remote_id=None,
                      record=lambda *_: None):
    """Publish a validated execution archive under the shared execution lock."""
    identity = evidence["executionSha256"]
    protocol.require(protocol.is_digest(digest) and protocol.is_digest(identity), "Invalid execution identity.")
    private = state_dir.lstat()
    protocol.require(stat.S_ISDIR(private.st_mode) and private.st_uid == os.geteuid()
                     and not (private.st_mode & 0o077), "Expected an owner-private execution state directory.")
    path = state_dir / f"execution-{identity}.json"
    with exclusive_file(path.with_suffix(".lock"), owner_private=True) as lock_fd:
        if lock_fd is None:
            return "busy", None
        return publish_locked_execution(path, lock_fd, digest, evidence, adapter, prior_request, prior_remote_id, record)


def queued_execution_binding(state_dir, digest):
    """Honor the receiver's retained receipt when publishing from a Workbench."""
    try:
        receipt, _ = load(state_dir / f"{digest}.mlflow.json", 4096)
    except FileNotFoundError:
        return None, None
    intent = {"format": "trollm.delivery-intent.v1", "target": "mlflow", "sha256": digest,
              "includeReviewedContent": False}
    protocol.fields(receipt, ("format", "state", "intentSha256", "requestSha256", "remoteId"),
                    ("reasonCode", "artifactWriteStarted", "executionMetrics"))
    protocol.require(receipt["format"] == "trollm.delivery-state.v1"
                     and receipt["intentSha256"] == sha(protocol.canonical(intent)), "Invalid execution delivery receipt.")
    request, remote_id = receipt["requestSha256"], receipt["remoteId"]
    if receipt["state"] in ("blocked", "error") and request is None and remote_id is None:
        return None, None
    protocol.require(receipt["state"] in ("creating", "fenced", "accepted", "completed")
                     and receipt.get("executionMetrics") is True and protocol.is_digest(request)
                     and (remote_id is None or isinstance(remote_id, str) and REMOTE_ID.fullmatch(remote_id)),
                     "Invalid execution delivery receipt.")
    return request, remote_id


def publish_locked_execution(path, lock_fd, digest, evidence, adapter, prior_request, prior_remote_id, record):
    pin = os.pread(lock_fd, 131, 0)
    pinned_request = None
    if pin:
        binding = re.fullmatch(rb"([a-f0-9]{64}) ([a-f0-9]{64})\n", pin)
        protocol.require(binding is not None, "Invalid execution lock binding.")
        archive, pinned_request = (value.decode("ascii") for value in binding.groups())
        if archive != digest:
            raise ExecutionConflict("A different archive is pinned for this execution.")
    if prior_request is None:
        prior_request, prior_remote_id = queued_execution_binding(path.parent, digest)
    try:
        state, _ = load(path, execution_metrics.MAX_BYTES)
    except FileNotFoundError:
        state = None
    if state is not None:
        protocol.fields(state, ("format", "archiveSha256", "requestSha256", "remoteId", "metricWrites",
                                "finishStarted", "verifiedMetrics", "finishedObserved"))
        protocol.require(state["format"] == "trollm.execution-delivery-state.v1"
                         and protocol.is_digest(state["archiveSha256"]), "Invalid shared execution state.")
        if state["archiveSha256"] != digest:
            raise ExecutionConflict("A different archive is pinned for this execution.")

    if prior_request is not None and state is None and pinned_request is None:
        raise ExecutionConflict("A delivery receipt remains but its shared execution state is missing.")
    payload = adapter.prepare(digest, {"target": "mlflow", "includeReviewedContent": False}, evidence)
    request = sha(protocol.canonical(payload))
    if pinned_request is not None and pinned_request != request:
        raise ExecutionConflict("A different destination or projection is pinned for this execution.")
    if prior_request is not None and (prior_request != request or
                                     (state is not None and prior_remote_id is not None
                                      and prior_remote_id != state["remoteId"])):
        raise ExecutionConflict("The recorded execution request or its shared state differs.")
    recovering = state is None and pinned_request is not None
    remote_id = prior_remote_id
    if state is not None:
        if state["requestSha256"] != request:
            raise ExecutionConflict("A different destination or projection is pinned for this execution.")
        remote_id = state["remoteId"]
        protocol.require((remote_id is None or isinstance(remote_id, str) and REMOTE_ID.fullmatch(remote_id))
                         and type(state["finishStarted"]) is bool and type(state["finishedObserved"]) is bool
                         and (remote_id is not None or not any(state[field] for field in
                              ("metricWrites", "finishStarted", "verifiedMetrics", "finishedObserved"))),
                         "Invalid shared execution state.")
        for field in ("metricWrites", "verifiedMetrics"):
            keys = state[field]
            protocol.require(isinstance(keys, list) and all(isinstance(key, str) for key in keys)
                             and len(keys) == len(set(keys)) and set(keys) <= payload["metrics"].keys(),
                             "Invalid shared execution state.")

    def done(phase):
        record(phase, request, remote_id)
        return phase, remote_id

    def retain_lock_binding():
        if pinned_request is None:
            # This inode stays locked and survives independent loss of the JSON
            # receipt. Leave an unreadable partial pin fenced on write failure.
            binding = f"{digest} {request}\n".encode("ascii")
            protocol.require(os.pwrite(lock_fd, binding, 0) == len(binding), "Could not retain execution lock binding.")
            os.fsync(lock_fd)
            sync_directory(path.parent)

    def retain_observations(status, missing):
        if state["finishedObserved"] and status != "FINISHED":
            raise ExecutionConflict("A previously finished MLflow execution changed status.")
        if set(missing).intersection(state["verifiedMetrics"]):
            raise ExecutionConflict("A previously verified MLflow execution metric is missing.")
        observed = state | {"remoteId": remote_id, "finishedObserved": status == "FINISHED",
                            "verifiedMetrics": sorted(payload["metrics"].keys() - set(missing))}
        if state != observed:
            atomic_json(path, observed)
            state.update(observed)

    try:
        if state is not None:
            retain_lock_binding()
        match = adapter.find(digest, payload)
        if (state is not None or recovering) and match is None:
            return done("fenced")
        if remote_id is not None and match != remote_id:
            raise ExecutionConflict("MLflow execution lookup differs from the recorded run.")
        if match is not None:
            protocol.require(isinstance(match, str) and REMOTE_ID.fullmatch(match),
                             "Invalid remote execution identity.")
            remote_id = match
            status, missing = adapter.execution_readback(payload, remote_id)
            if recovering and (status != "FINISHED" or missing):
                return done("fenced")
        else:
            adapter.require_execution_target()
        if state is None:
            retain_lock_binding()
            state = {"format": "trollm.execution-delivery-state.v1", "archiveSha256": digest,
                     "requestSha256": request, "remoteId": None, "metricWrites": [], "finishStarted": False,
                     "verifiedMetrics": [], "finishedObserved": False}
            if remote_id is None:
                atomic_json(path, state)

        if remote_id is None:
            record("creating", request, None)
            remote_id = adapter.create(digest, payload)
            protocol.require(isinstance(remote_id, str) and REMOTE_ID.fullmatch(remote_id),
                             "Invalid remote execution identity.")
            state["remoteId"] = remote_id
            atomic_json(path, state)
            status, missing = adapter.execution_readback(payload, remote_id)
        retain_observations(status, missing)
        record("accepted", request, remote_id)

        if set(missing).intersection(state["metricWrites"]):
            return done("fenced")
        for index in range(0, len(missing), 100):
            adapter.require_execution_target()
            keys = missing[index:index + 100]
            rows = [adapter.metric(key, payload["metrics"][key], 0, 0) for key in keys]
            state["metricWrites"].extend(keys)
            atomic_json(path, state)
            adapter.require_execution_target()
            adapter.client.log_batch(remote_id, metrics=rows, synchronous=True)
        if missing:
            status, missing = adapter.execution_readback(payload, remote_id)
            retain_observations(status, missing)
            if missing:
                return done("fenced")
        if status != "FINISHED":
            if state["finishStarted"]:
                return done("fenced")
            adapter.require_execution_target()
            state["finishStarted"] = True
            atomic_json(path, state)
            adapter.require_execution_target()
            adapter.client.set_terminated(remote_id, "FINISHED")
            status, missing = adapter.execution_readback(payload, remote_id)
            retain_observations(status, missing)
            if status != "FINISHED" or missing:
                return done("fenced")
        return done("completed")
    except (ExecutionConflict, ExecutionContextError):
        raise
    except Exception:
        if state is None and not recovering:
            raise
        # Preserve the last identity verified by the intent or its readback.
        remote_id = state["remoteId"] if state is not None else prior_remote_id
        return done("fenced")


class EvalHub:
    def __init__(self, url, token, tenant, handoffs, ca_file=None):
        self.url, self.tenant = https_endpoint(url), tenant
        protocol.require(re.fullmatch(r"[A-Za-z0-9./_~+-]+={0,4}", token or "") is not None
                         and len(token) <= 8192, "Missing EvalHub bearer token.")
        protocol.require(tenant is None or SAFE_NAME.fullmatch(tenant), "Invalid EvalHub tenant.")
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if tenant is not None:
            self.headers["X-Tenant"] = tenant
        if ca_file:
            import ssl
            from urllib.request import HTTPSHandler
            self.opener = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))
        else:
            self.opener = build_opener(NoRedirect())
        self.handoffs = handoffs

    def prepare(self, key, intent, evidence):
        protocol.require(evidence.get("format") not in (phase_metrics.FORMAT, frozen_metrics.FORMAT, execution_metrics.FORMAT),
                         "This format requires numeric MLflow delivery.")
        protocol.require(intent.get("target", "evalhub") == "evalhub", "Expected a live EvalHub delivery.")
        protocol.require("modelCheck" not in evidence, "A device model check has its own local workload and scorer.")
        case_sha = evidence.get("casePackSha256")
        if evidence.get("format") == case_results.FORMAT:
            pack, records = case_results.checked(evidence)
            pins = {record["trial"].get("modelSha256") for record in records if record["axis"] == "semanticQuality"}
            num_cases = len(pack["cases"])
        else:
            _tags, _metrics = metrics_and_pins(evidence)
            pins = {model.get("modelSha256") for model in evidence["models"]}
            num_cases = len(evidence.get("evaluationCaseIds", []))
        protocol.require(protocol.is_digest(case_sha) and len(pins) == 1
                         and all(protocol.is_digest(pin) for pin in pins), "Missing reviewed case or model pin.")
        model_sha = next(iter(pins))
        selected = [row for row in self.handoffs if row["casePackSha256"] == case_sha and row["modelSha256"] == model_sha]
        protocol.require(len(selected) == 1, "Case and model pair is not allowlisted for EvalHub.")
        config = selected[0]
        protocol.require(num_cases == config["caseCount"], "Reviewed case count differs from the staged dataset.")
        task_args = {"case_pack_sha256": case_sha, "model_alias": config["modelAlias"]}
        if "requestProfile" in config or "requestProfileSha256" in config:
            profile_sha256 = config.get("requestProfileSha256")
            profile = protocol.evalhub_request_profile(config.get("requestProfile"), profile_sha256)
            task_args.update(request_profile_json=profile.decode("utf-8"), request_profile_sha256=profile_sha256)
        return {
            "url": self.url, "tenant": self.tenant, "request": {
                "name": f"trollm-{key}", "tags": [f"trollm-sha256-{key}"],
                "model": {"name": config["modelAlias"], "url": config["modelUrl"], "auth": {"secret_ref": config["secretRef"]}},
                "benchmarks": [{
                    "id": "inspect/custom", "provider_id": "inspect",
                    "test_data_ref": {"type": "data_set", "pvc": {"claim_name": config["datasetPvc"]}},
                    "parameters": {
                        "task": "/test_data/disambiguation_task.py@disambiguation",
                        "task_args": task_args,
                        "num_examples": num_cases, "sandbox": "none", "max_tasks": 1,
                        "timeout_s": config["timeoutSeconds"],
                    },
                    "primary_score": {"metric": "exact_text/accuracy", "lower_is_better": False},
                }],
            },
        }

    def request(self, operation, method, path, expected, body=None, *, resource="jobs"):
        headers = self.headers.copy()
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.url + f"/api/v1/evaluations/{resource}" + path,
                          data=None if body is None else protocol.canonical(body), headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=15) as reply:
                status = reply.status
                if valid_http_status(status) and status == expected:
                    data = reply.read(1024 * 1024 + 1)
                    protocol.require(len(data) <= 1024 * 1024, "EvalHub reply exceeds bound.")
                    return protocol.document(data)
        except HTTPError as error:
            status = error.code
            error.close()
        protocol.require(valid_http_status(status), "Invalid EvalHub HTTP status.")
        raise EvalHubHttpError(operation, status)

    def find(self, key, payload):
        name = payload["request"]["name"]
        results = self.request("lookup", "GET", "?" + urlencode({"name": name, "limit": 3}), 200)
        items = results.get("items")
        page = results.get("page") or {}
        protocol.require(isinstance(items, list) and len(items) <= 3 and not results.get("next")
                         and isinstance(page, dict) and not page.get("next"),
                         "Bounded exact EvalHub lookup failed.")
        matches = [row for row in items if row.get("name") == name]
        protocol.require(len(matches) <= 1, "Duplicate EvalHub submissions.")
        if not matches:
            return None
        remote_id = matches[0]["resource"]["id"]
        protocol.require(isinstance(remote_id, str) and REMOTE_ID.fullmatch(remote_id), "Invalid remote job identity.")
        self.complete(key, payload, remote_id, None, None)
        return remote_id

    def create(self, key, payload):
        reply = self.request("create", "POST", "", 202, payload["request"])
        return reply["resource"]["id"]

    def complete(self, key, payload, remote_id, _data, _mark_artifact_write):
        returned = self.request("readback", "GET", "/" + remote_id, 200)
        expected = payload["request"]
        benchmarks = returned.get("benchmarks")
        protocol.require(returned.get("name") == expected["name"] and returned["resource"]["id"] == remote_id
                         and returned.get("tags") == expected["tags"]
                         and all(returned["model"].get(key) == value for key, value in expected["model"].items())
                         and isinstance(benchmarks, list) and len(benchmarks) == 1,
                         "EvalHub readback lacks the exact selected job identity.")
        requested = expected["benchmarks"][0]
        actual = benchmarks[0]
        for key in ("id", "provider_id", "test_data_ref", "parameters"):
            protocol.require(actual.get(key) == requested[key], "EvalHub staging readback differs.")
        score = actual.get("primary_score", {})
        protocol.require(score.get("metric") == requested["primary_score"]["metric"]
                         and score.get("lower_is_better", False) is False,
                         "EvalHub scoring readback differs.")


def load_handoffs(path):
    # Operator-selected config supports Kubernetes atomic projection symlinks.
    document, _ = load(Path(path).resolve(strict=True), 128 * 1024)
    protocol.fields(document, ("format", "entries"))
    rows = document["entries"]
    protocol.require(document["format"] == "trollm.evalhub-handoffs.v1" and isinstance(rows, list)
                     and 0 < len(rows) <= 64, "Invalid EvalHub handoff allowlist.")
    for row in rows:
        protocol.fields(row, ("casePackSha256", "modelSha256", "modelUrl", "modelAlias",
                              "secretRef", "datasetPvc", "caseCount", "timeoutSeconds"),
                        ("requestProfile", "requestProfileSha256"))
        protocol.require(all(protocol.is_digest(row[name]) for name in ("casePackSha256", "modelSha256"))
                         and isinstance(row["modelAlias"], str) and protocol.ID.fullmatch(row["modelAlias"])
                         and all(isinstance(row[name], str) and SAFE_NAME.fullmatch(row[name])
                                 for name in ("secretRef", "datasetPvc"))
                         and protocol.uint(row["caseCount"], 32) and 1 <= row["caseCount"] <= 32
                         and protocol.uint(row["timeoutSeconds"], 32) and 10 <= row["timeoutSeconds"] <= 7200,
                         "Invalid EvalHub handoff identity.")
        if "requestProfile" in row or "requestProfileSha256" in row:
            protocol.evalhub_request_profile(row.get("requestProfile"), row.get("requestProfileSha256"))
        model_url = row["modelUrl"]
        model = urlsplit(model_url)
        internal_http = (model.scheme == "http" and model.hostname and model.hostname.endswith(".svc.cluster.local")
                         and model.username is None and model.password is None and not model.query and not model.fragment
                         and not any(c.isspace() for c in model_url))
        if not internal_http:
            https_endpoint(model_url)
    return rows


class RecordedEvalHub(EvalHub):
    """Submit one operator-authorized archive to a model-free recorded provider."""

    def __init__(self, url, token, tenant, handoffs, ca_file=None):
        protocol.require(tenant, "Missing recorded EvalHub tenant.")
        super().__init__(url, token, tenant, handoffs, ca_file)

    def prepare(self, key, intent, evidence):
        protocol.require(intent.get("target") == EVALHUB_RECORDED and intent.get("includeReviewedContent") is False
                         and evidence.get("format") == case_results.FORMAT,
                         "Recorded EvalHub requires a reviewed frozen case-results archive.")
        config = self.handoffs.get(key)
        protocol.require(config is not None, "Archive is not allowlisted for recorded EvalHub.")
        pack, records = case_results.checked(evidence)
        protocol.require(evidence["casePackSha256"] == config["casePackSha256"]
                         and len(pack["cases"]) == config["caseCount"],
                         "Recorded case pack or case count differs from the staged input.")
        rows = [row for row in records if row.get("trial", {}).get("candidate") == config["candidate"]]
        report_digests = {row["source"].get("sha256") for row in rows}
        protocol.require(any(row["axis"] == "deviceFitness" for row in rows) and len(report_digests) == 1
                         and all(protocol.is_digest(pin) for pin in report_digests)
                         and all(row["axis"] in ("deviceFitness", "semanticQuality")
                                 and row["source"]["kind"] in ("host", "device")
                                 and row["source"]["name"] == "Frozen local model call"
                                 and row["trial"].get("modelSha256") == config["modelSha256"]
                                 and row["trial"]["id"].startswith("frozen-")
                                 and protocol.is_digest(row["trial"]["id"].removeprefix("frozen-"))
                                 for row in rows),
                         "Selected candidate and model lack matching confirmed frozen observations.")
        request = job_request(key, config["comparisonSha256"], config["candidate"], config["modelSha256"],
                              config["providerId"], config["datasetPvc"], config["caseCount"])
        payload = {"url": self.url, "tenant": self.tenant, "providerSpecSha256": config["providerSpecSha256"],
                   "request": request}
        if "jobOwner" in config:
            payload["jobOwner"] = config["jobOwner"]
        return payload

    def check_provider(self, payload):
        provider_id = payload["request"]["benchmarks"][0]["provider_id"]
        returned = self.request("provider", "GET", "/" + provider_id, 200, resource="providers")
        resource = returned.get("resource")
        protocol.require(isinstance(resource, dict) and resource.get("id") == provider_id
                         and resource.get("tenant") == self.tenant
                         and provider_spec_sha256(returned) == payload["providerSpecSha256"],
                         "Recorded EvalHub provider differs from the reviewed specification.")

    def create(self, key, payload):
        reply = self.request("create", "POST", "", 202, payload["request"])
        remote_id = reply["resource"]["id"]
        # The 202 returns the job config. Check its ownership before the worker
        # saves an ID it would later trust for reconciliation.
        verify_job_config(reply, payload["request"], remote_id, self.tenant, owner=payload.get("jobOwner"))
        return remote_id

    def complete(self, key, payload, remote_id, _data, _mark_artifact_write):
        protocol.require(isinstance(remote_id, str) and EVALHUB_ID.fullmatch(remote_id),
                         "Invalid recorded EvalHub job ID.")
        reply = self.request("readback", "GET", "/" + remote_id, 200)
        verify_job_config(reply, payload["request"], remote_id, self.tenant, owner=payload.get("jobOwner"))
        self.check_provider(payload)


def load_recorded_handoffs(path):
    # Operator-selected config supports Kubernetes atomic projection symlinks.
    document, _ = load(Path(path).resolve(strict=True), 128 * 1024)
    protocol.fields(document, ("format", "entries"))
    rows = document["entries"]
    protocol.require(document["format"] == EVALHUB_RECORDED_FORMAT and isinstance(rows, list)
                     and 0 < len(rows) <= 64, "Invalid recorded EvalHub handoff allowlist.")
    by_archive = {}
    for row in rows:
        digests = ("archiveSha256", "comparisonSha256", "casePackSha256", "modelSha256", "providerSpecSha256")
        protocol.fields(row, (*digests, "candidate", "providerId", "datasetPvc", "caseCount"), ("jobOwner",))
        protocol.identifier(row["candidate"])
        if "jobOwner" in row:
            protocol.label(row["jobOwner"])
        protocol.require(all(protocol.is_digest(row[name]) for name in digests)
                         and isinstance(row["providerId"], str) and EVALHUB_ID.fullmatch(row["providerId"])
                         and isinstance(row["datasetPvc"], str) and PVC_NAME.fullmatch(row["datasetPvc"])
                         and type(row["caseCount"]) is int and 1 <= row["caseCount"] <= EVALHUB_RECORDED_MAX_CASES,
                         "Invalid recorded EvalHub handoff identity.")
        key = row["archiveSha256"]
        protocol.require(key not in by_archive, "Recorded EvalHub permits one handoff per archive.")
        by_archive[key] = row
    return by_archive


def process(root, path, adapter, *, observed_http=None, recheck_execution=True):
    digest, mode = QUEUE_NAME.fullmatch(path.name).groups()
    remote_id_pattern = EVALHUB_ID if mode == EVALHUB_RECORDED else REMOTE_ID
    state_dir = root / "state"
    with exclusive(state_dir / f"{digest}.{mode}.lock") as locked:
        if not locked:
            return "busy"
        intent = intent_for(path, digest, mode)
        state_path = state_dir / path.name
        try:
            state, _ = load(state_path, 4096)
        except FileNotFoundError:
            state = None
        expected_intent = sha(protocol.canonical(intent))
        if state is not None:
            protocol.fields(state, ("format", "state", "intentSha256", "requestSha256", "remoteId"),
                            ("reasonCode", "artifactWriteStarted", "executionMetrics"))
            phase = state["state"]
            unstarted = phase in ("blocked", "error")
            protocol.require(state["format"] == "trollm.delivery-state.v1" and state["intentSha256"] == expected_intent
                             and phase in ("creating", "fenced", "accepted", "completed", "blocked", "error")
                             and type(state.get("artifactWriteStarted", False)) is bool
                             and type(state.get("executionMetrics", False)) is bool
                             and (state["remoteId"] is None or
                                  (isinstance(state["remoteId"], str) and remote_id_pattern.fullmatch(state["remoteId"])))
                             and ((unstarted and state["remoteId"] is None and state["requestSha256"] is None
                                   and not state.get("artifactWriteStarted", False))
                                  or (not unstarted and protocol.is_digest(state["requestSha256"]))),
                             "Invalid delivery state.")
            if phase == "blocked" or (phase == "completed" and not (state.get("executionMetrics") and recheck_execution)):
                return phase
            if phase == "error":
                state = None

        def record_unstarted(phase, reason):
            if state is not None:
                # Never disguise an accepted or ambiguous remote write as a
                # preflight failure, even when the target is now unavailable.
                atomic_json(state_path, state | {"state": "fenced"})
                return "fenced"
            atomic_json(state_path, {"format": "trollm.delivery-state.v1", "state": phase,
                                     "intentSha256": expected_intent, "requestSha256": None,
                                     "remoteId": None, "reasonCode": reason})
            return phase

        try:
            evidence, data = load(root / f"{digest}.json", MAX_EVIDENCE)
            protocol.require(sha(data) == digest, "Evidence digest changed.")
            if evidence.get("format") == phase_metrics.FORMAT:
                require_phase_metrics_intent(intent)
                phase_metrics.check_wire(data)
            if evidence.get("format") == frozen_metrics.FORMAT:
                require_frozen_metrics_intent(intent)
                protocol.require(len(data) <= frozen_metrics.MAX_BYTES, "Frozen session metrics archive exceeds its limit.")
                frozen_metrics.validate(evidence)
            execution = evidence.get("format") == execution_metrics.FORMAT
            if execution:
                protocol.require(mode == "mlflow", "Execution metrics require numeric MLflow delivery.")
                evidence = execution_metrics.check_wire(data)
            else:
                payload = adapter.prepare(digest, intent, evidence)
        except (FileNotFoundError, ValueError, RecursionError):
            return record_unstarted("blocked", "invalid-evidence")
        except Exception:
            return record_unstarted("error", "target-unavailable")

        if execution:
            def record_execution(phase, request, remote_id):
                nonlocal state
                state = {"format": "trollm.delivery-state.v1", "state": phase, "intentSha256": expected_intent,
                         "requestSha256": request, "remoteId": remote_id, "executionMetrics": True}
                atomic_json(state_path, state)

            try:
                previous = state or {}
                phase, _ = publish_execution(state_dir, digest, evidence, adapter,
                                             prior_request=previous.get("requestSha256"),
                                             prior_remote_id=previous.get("remoteId"), record=record_execution)
                return phase
            except ExecutionConflict:
                return record_unstarted("blocked", "execution-conflict")
            except Exception:
                return record_unstarted("error", "target-unavailable")

        request_sha = sha(protocol.canonical(payload))

        def observe_http(error):
            if (mode in ("evalhub", EVALHUB_RECORDED) and isinstance(error, EvalHubHttpError)
                    and error.operation in EVALHUB_OPERATIONS and valid_http_status(error.status)):
                if observed_http is not None:
                    observed_http[error.operation] = error.status
                record_http_evidence(state_path, expected_intent, request_sha, error)

        if state is None:
            try:
                remote_id = adapter.find(digest, payload)
                if remote_id is None and mode == EVALHUB_RECORDED:
                    adapter.check_provider(payload)
            except Exception as error:
                observe_http(error)
                return record_unstarted("error", "target-unavailable")
            state = {"format": "trollm.delivery-state.v1", "state": "creating", "intentSha256": expected_intent,
                     "requestSha256": request_sha, "remoteId": None, "artifactWriteStarted": False}
            atomic_json(state_path, state)
            if remote_id is None:
                # If interrupted from this point, a missing positive remote
                # lookup never yields a second creation request.
                try:
                    remote_id = adapter.create(digest, payload)
                except Exception as error:
                    observe_http(error)
                    atomic_json(state_path, state | {"state": "fenced"})
                    raise
        else:
            protocol.require(state["requestSha256"] == request_sha, "Operator destination or request changed.")
            try:
                remote_id = state["remoteId"] or adapter.find(digest, payload)
            except EvalHubHttpError as error:
                observe_http(error)
                raise
        if remote_id is None:
            atomic_json(state_path, state | {"state": "fenced"})
            return "fenced"
        protocol.require(isinstance(remote_id, str) and remote_id_pattern.fullmatch(remote_id), "Invalid remote identity.")
        attempted = state.get("artifactWriteStarted", bool(state["remoteId"] and intent["includeReviewedContent"]))
        state = state | {"state": "accepted", "remoteId": remote_id, "artifactWriteStarted": attempted}
        atomic_json(state_path, state)

        def mark_artifact_write():
            protocol.require(not state["artifactWriteStarted"], "Previous artifact write requires positive readback.")
            state["artifactWriteStarted"] = True
            atomic_json(state_path, state)

        try:
            adapter.complete(digest, payload, remote_id, data, mark_artifact_write)
        except Exception as error:
            observe_http(error)
            atomic_json(state_path, state | {"state": "fenced"})
            raise
        atomic_json(state_path, state | {"state": "completed"})
        return "completed"


class UnavailableTarget:
    def prepare(self, *args, **kwargs):
        raise RuntimeError("Configured target unavailable.")


def mlflow_from_environment():
    uri = https_endpoint(os.environ.get("MLFLOW_TRACKING_URI", ""))
    experiment = os.environ.get("TROLLM_MLFLOW_EXPERIMENT")
    workspace = os.environ.get("MLFLOW_WORKSPACE")
    protocol.require(experiment and len(experiment) <= 128 and os.environ.get("MLFLOW_TRACKING_TOKEN")
                     and (workspace is None or SAFE_NAME.fullmatch(workspace)), "Missing MLflow operator settings.")
    os.environ["MLFLOW_ENABLE_PROXY_MULTIPART_UPLOAD"] = "false"
    os.environ["MLFLOW_ENABLE_PROXY_MULTIPART_DOWNLOAD"] = "false"
    # SDK metadata requests share the tracking trust boundary. A 307 could
    # otherwise resend the original request body to a new origin.
    os.environ["MLFLOW_ALLOW_HTTP_REDIRECTS"] = "false"
    os.environ["MLFLOW_HTTP_REQUEST_MAX_RETRIES"] = "0"
    os.environ["MLFLOW_HTTP_REQUEST_TIMEOUT"] = "15"
    os.environ["MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT"] = "true"
    os.environ["MLFLOW_TRACKING_INSECURE_TLS"] = "false"
    # The operator selected a tracking server. The SDK's usage collector has
    # a separate destination and initializes when MLflow is first imported.
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    import mlflow
    from mlflow.entities import Metric
    from mlflow.utils.workspace_context import get_request_workspace
    mlflow.set_workspace(workspace)
    protocol.require(get_request_workspace() == workspace, "MLflow workspace context differs from operator settings.")
    proxy = TrackingArtifactProxy(uri, workspace, os.environ["MLFLOW_TRACKING_TOKEN"],
                                  os.environ.get("MLFLOW_TRACKING_SERVER_CERT_PATH"))
    return Mlflow(mlflow.MlflowClient(tracking_uri=uri), experiment, Metric, uri, workspace,
                  os.environ.get("TROLLM_MLFLOW_ARTIFACT_ROOT", "mlflow-artifacts:/"), proxy=proxy,
                  request_workspace=get_request_workspace)


def evalhub_from_environment():
    path = os.environ.get("TROLLM_EVALHUB_HANDOFFS")
    protocol.require(path, "Missing EvalHub handoff allowlist.")
    return EvalHub(os.environ.get("TROLLM_EVALHUB_URL", ""), os.environ.get("TROLLM_EVALHUB_TOKEN"),
                   os.environ.get("TROLLM_EVALHUB_TENANT"), load_handoffs(path),
                   os.environ.get("TROLLM_EVALHUB_CA_FILE"))


def recorded_evalhub_from_environment():
    path = os.environ.get("TROLLM_EVALHUB_RECORDED_HANDOFFS")
    protocol.require(path, "Missing recorded EvalHub handoff allowlist.")
    return RecordedEvalHub(os.environ.get("TROLLM_EVALHUB_URL", ""), os.environ.get("TROLLM_EVALHUB_TOKEN"),
                           os.environ.get("TROLLM_EVALHUB_TENANT"), load_recorded_handoffs(path),
                           os.environ.get("TROLLM_EVALHUB_CA_FILE"))


def adapters_from_environment():
    adapters = {}
    targets = os.environ.get("TROLLM_DELIVERY_TARGETS")
    if targets is not None:
        enabled = set(targets.split(","))
        protocol.require(enabled and enabled <= {"mlflow", "evalhub", EVALHUB_RECORDED}, "Unknown configured delivery target.")
    else:
        enabled = {name for name, setting in (("mlflow", "MLFLOW_TRACKING_URI"), ("evalhub", "TROLLM_EVALHUB_URL"))
                   if os.environ.get(setting)}
    for target, factory in (("mlflow", mlflow_from_environment), ("evalhub", evalhub_from_environment),
                            (EVALHUB_RECORDED, recorded_evalhub_from_environment)):
        if target in enabled:
            try:
                adapters[target] = factory()
            except Exception:
                # Provider exception messages can contain private endpoints,
                # response bodies or credentials.
                adapters[target] = UnavailableTarget()
    return adapters


def run(root, adapters, *, recheck_execution=False):
    queue = root / "queue"
    (root / "state").mkdir(mode=0o700, exist_ok=True)
    failed = False
    for path in sorted(queue.glob("*.json")):
        match = QUEUE_NAME.fullmatch(path.name)
        if match:
            adapter = adapters.get(match[2].removesuffix("-content")) or UnavailableTarget()
            observed = {}
            try:
                result = process(root, path, adapter, observed_http=observed, recheck_execution=recheck_execution)
                if result not in ("fenced", "blocked", "error"):
                    continue
            except Exception as error:
                # Exception text can contain server responses, URLs or credentials.
                result = f"incomplete ({type(error).__name__})"
            detail = "".join(f" [{operation} HTTP {status}]" for operation, status in sorted(observed.items()))
            print(f"{path.name} delivery {result}{detail}", file=sys.stderr)
            failed = True
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--evalhub-http-evidence", metavar="SHA256",
                      help="read bounded HTTP failures associated with this local EvalHub delivery")
    mode.add_argument("--evalhub-recorded-http-evidence", metavar="SHA256",
                      help="read bounded HTTP failures associated with this local recorded EvalHub delivery")
    args = parser.parse_args()
    target = EVALHUB_RECORDED if args.evalhub_recorded_http_evidence is not None else "evalhub"
    evidence_digest = args.evalhub_recorded_http_evidence if target == EVALHUB_RECORDED else args.evalhub_http_evidence
    if evidence_digest is not None:
        if not protocol.is_digest(evidence_digest):
            parser.error("Expected an archive SHA-256 digest.")
        try:
            evidence = evalhub_http_evidence(args.root, evidence_digest, target)
        except (OSError, ValueError, RecursionError):
            parser.exit(1, "Could not verify local EvalHub HTTP evidence.\n")
        print(protocol.canonical(evidence).decode("utf-8"))
        return 0
    logging.disable(logging.CRITICAL)
    try:
        while True:
            connections = adapters_from_environment()
            failed = run(args.root, connections, recheck_execution=args.once)
            if args.once:
                return int(failed)
            time.sleep(15)
    except Exception as error:
        parser.exit(1, f"Delivery worker unavailable ({type(error).__name__}).\n")


if __name__ == "__main__":
    sys.exit(main())
