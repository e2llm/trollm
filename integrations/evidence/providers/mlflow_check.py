#!/usr/bin/env python3
"""Verify an explicitly selected synthetic projection in a disposable MLflow experiment."""

import argparse
import json
import os
import re
import time
import uuid
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from proof_files import canonical_digest, load_document


# Complete MLflow projection of the enrolled examples/cases.json and
# examples/observations.jsonl. The regression test regenerates it through the reader.
SYNTHETIC_SHA256 = "d1ac18cf0baf66e0937485699d142e53d8f760242f8ac216e76022ef4128f34d"


class TrialConflict(ValueError):
    pass


def read_runs(client, experiment):
    runs = {}
    token = None
    while True:
        page = client.search_runs([experiment], max_results=100, page_token=token)
        for run in page:
            key = run.data.tags["trollm.evidence_id"]
            if key in runs:
                raise ValueError("duplicate evidence identity in MLflow")
            runs[key] = run
        token = page.token
        if not token:
            return runs


def score(row):
    response = row["outcome"] == "response"
    if response != ("response" in row) or response != ("local_exact_score" in row):
        raise ValueError("response and score presence must match the attempted outcome")
    values = {"attempted": 1, "answered": int(response)}
    if response:
        if row["rubric"] != "exact-text":
            raise ValueError("unsupported rubric")
        values["exact_text"] = int(row["response"] == row["ground_truth"])
        if row["local_exact_score"] != values["exact_text"]:
            raise ValueError("incorrect local exact-text score")
    return values


def checked_row(run, expected):
    row = {name: json.loads(value) for name, value in run.data.params.items()}
    if "exact_text" in run.data.metrics:
        row["local_exact_score"] = run.data.metrics["exact_text"]
    if (row != expected or run.data.metrics != score(row) or run.info.status != "FINISHED"
            or run.data.tags["trollm.trial_id"] != row["trial_id"]):
        raise TrialConflict("retrieved MLflow trial differs from its selected observation")
    return row


def log_missing(client, experiment, rows):
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    from mlflow.entities import Metric, Param

    existing = read_runs(client, experiment)
    for row in rows:
        if row["evidence_id"] in existing:
            checked_row(existing[row["evidence_id"]], row)
    created = 0
    for row in rows:
        key = row["evidence_id"]
        if key in existing:
            continue
        values = score(row)
        run = client.create_run(experiment, tags={"trollm.evidence_id": key, "trollm.trial_id": row["trial_id"]})
        params = [Param(name, json.dumps(value, ensure_ascii=False)) for name, value in row.items()
                  if name != "local_exact_score"]
        now = time.time_ns() // 1_000_000
        metrics = [Metric(name, value, now, 0) for name, value in values.items()]
        client.log_batch(run.info.run_id, metrics=metrics, params=params, synchronous=True)
        client.set_terminated(run.info.run_id)
        created += 1
    return created


def verify(client, experiment, document):
    expected = {row["evidence_id"]: row for row in document["rows"]}
    runs = read_runs(client, experiment)
    if len(expected) != len(document["rows"]) or runs.keys() != expected.keys():
        raise ValueError("projected and retrieved evidence identities differ")
    by_candidate = defaultdict(list)
    for key, run in runs.items():
        row = checked_row(run, expected[key])
        by_candidate[row["candidate"]].append(row)
    measured = []
    case_count = len(document["case_ids"])
    for candidate, group in sorted(by_candidate.items()):
        answered = [r for r in group if r["outcome"] == "response"]
        correct = sum(int(r["local_exact_score"]) for r in answered)
        measured.append({"candidate": candidate, "attempted": len(group), "answered": len(answered),
                         "correct": correct, "error": sum(r["outcome"] == "error" for r in group),
                         "timeout": sum(r["outcome"] == "timeout" for r in group),
                         "correct_per_attempt": correct / len(group),
                         "correct_per_answer": correct / len(answered) if answered else None,
                         "cases_without_semantic_outcome": case_count - len({r["case_id"] for r in group})})
    if measured != document["candidates"]:
        raise ValueError("retrieved MLflow candidate totals differ from the portable projection")
    return {key: run.info.run_id for key, run in runs.items()}, measured


def check(path, workspace):
    document = load_document(path)
    if canonical_digest(document) != SYNTHETIC_SHA256:
        raise ValueError("only the bundled synthetic MLflow projection can be published by this proof")
    uri = os.environ.get("MLFLOW_TRACKING_URI", "")
    if len(uri) > 2048 or any(c.isspace() for c in uri):
        raise ValueError("invalid tracking URI")
    dest = urlsplit(uri)
    if (dest.scheme != "https" or not dest.hostname or dest.username is not None or dest.password is not None
            or dest.query or dest.fragment):
        raise ValueError("expected an HTTPS tracking URI without embedded credentials, query or fragment")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", workspace) or os.environ.get("MLFLOW_WORKSPACE") != workspace:
        raise ValueError("the named ODH workspace and MLFLOW_WORKSPACE must agree")
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    os.environ["MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT"] = "true"
    import mlflow
    from mlflow import MlflowClient

    mlflow.set_workspace(workspace)
    client = MlflowClient()
    experiment = client.create_experiment(f"trollm-synthetic-{uuid.uuid4().hex}")
    try:
        created = log_missing(client, experiment, document["rows"])
        ids, measured = verify(client, experiment, document)
        repeated = log_missing(client, experiment, document["rows"])
        changed = {**document["rows"][0], "query": document["rows"][0]["query"] + " changed"}
        try:
            log_missing(client, experiment, [changed])
        except TrialConflict:
            pass
        else:
            raise ValueError("conflicting evidence ID was accepted")
        next_ids, next_measured = verify(client, experiment, document)
        if created != len(ids) or repeated or ids != next_ids or measured != next_measured:
            raise ValueError("re-import changed MLflow trial identities, counts or scores")
    finally:
        client.delete_experiment(experiment)
    if client.get_experiment(experiment).lifecycle_stage != "deleted":
        raise ValueError("disposable experiment deletion was not confirmed")
    return {"mlflow_client": mlflow.__version__, "case_pack_id": document["case_pack_id"],
            "case_pack_sha256": document["case_pack_sha256"], "trials_verified": len(ids),
            "second_import_created": repeated, "conflict_rejected": True,
            "experiment_soft_deleted": True, "candidates": measured}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projection", type=Path)
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args()
    try:
        result = check(args.projection, args.workspace)
    except Exception as error:
        parser.exit(1, f"MLflow proof failed ({type(error).__name__}). Check the selected fixture, workspace and service access.\n")
    print(json.dumps(result, sort_keys=True))
