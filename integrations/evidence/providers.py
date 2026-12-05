#!/usr/bin/env python3
"""Project selected semantic trials into offline Foundry requests or MLflow rows."""

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

if __package__:
    from . import protocol
else:
    import protocol


PROVENANCE = {"modelSha256": "model_sha256", "flowSha256": "flow_sha256",
              "settingsSha256": "settings_sha256", "runtimeRevision": "runtime_revision"}
MAX_PROJECTION_BYTES = 32 * 1024 * 1024
ENCODER = json.JSONEncoder(ensure_ascii=False, allow_nan=False, indent=2)


def semantic_rows(pack, digest, records):
    cases = {case["id"]: case for case in pack["cases"]}
    rows = []
    for record in records:
        if record["axis"] != "semanticQuality":
            continue
        trial = record["trial"]
        case = cases[trial["caseId"]]
        if case["rubric"] != "exact-text":
            raise ValueError(f"unsupported rubric for {case['id']}")
        data = record["data"]
        row = {
            "case_pack_id": pack["id"],
            "case_pack_sha256": digest,
            "case_id": case["id"],
            "trial_id": trial["id"],
            "evidence_id": record["id"],
            "evidence_sha256": hashlib.sha256(protocol.canonical(record)).hexdigest(),
            "candidate": trial["candidate"],
            "repeat": trial.get("repeat", 1),
            "source_kind": record["source"]["kind"],
            "scenario": case["scenario"],
            "query": case["query"],
            "ground_truth": case["reference"],
            "rubric": case["rubric"],
            "outcome": data["outcome"],
        }
        for src, dest in PROVENANCE.items():
            if src in trial:
                row[dest] = trial[src]
        if data["outcome"] == "response":
            row["response"] = data["response"]
            row["local_exact_score"] = int(data["response"] == case["reference"])
        rows.append(row)
    return sorted(rows, key=lambda row: (row["candidate"], row["case_id"], row["repeat"], row["trial_id"]))


def candidate_totals(rows, case_ids):
    groups = defaultdict(list)
    for row in rows:
        groups[row["candidate"]].append(row)
    totals = []
    case_count = len(case_ids)
    for candidate, group in sorted(groups.items()):
        answered = sum(row["outcome"] == "response" for row in group)
        correct = sum(row.get("local_exact_score", 0) for row in group)
        missing = case_count - len({row["case_id"] for row in group})
        totals.append({
            "candidate": candidate, "attempted": len(group), "answered": answered,
            "correct": correct, "timeout": sum(row["outcome"] == "timeout" for row in group),
            "error": sum(row["outcome"] == "error" for row in group),
            "correct_per_attempt": correct / len(group),
            "correct_per_answer": correct / answered if answered else None,
            "cases_without_semantic_outcome": missing,
        })
    return totals


def foundry_requests(rows, pack_id):
    items = [{key: value for key, value in row.items() if key != "local_exact_score"}
             for row in rows if row["outcome"] == "response"]
    fields = ("case_pack_id", "case_pack_sha256", "case_id", "trial_id", "evidence_id", "evidence_sha256", "candidate",
              "source_kind", "scenario", "query", "ground_truth", "rubric", "outcome", "response")
    properties = {key: {"type": "string"} for key in fields}
    properties["repeat"] = {"type": "integer"}
    for key in PROVENANCE.values():
        properties[key] = {"type": "string"}
    definition = {
        "name": f"{pack_id} exact text",
        "data_source_config": {
            "type": "custom", "include_sample_schema": False,
            "item_schema": {"type": "object", "properties": properties, "required": [*fields, "repeat"]},
        },
        "testing_criteria": [{"name": "exact_text", "type": "string_check", "operation": "eq",
                              "input": "{{item.response}}", "reference": "{{item.ground_truth}}"}],
    }
    run = None
    if items:
        run = {
            "name": f"{pack_id} prerecorded responses",
            "data_source": {"type": "jsonl", "source": {
                "type": "file_content", "content": [{"item": item} for item in items],
            }},
        }
    return definition, run


def project(provider, pack, digest, records):
    rows = semantic_rows(pack, digest, records)
    case_ids = [case["id"] for case in pack["cases"]]
    document = {"case_pack_id": pack["id"], "case_pack_sha256": digest, "case_ids": case_ids,
                "candidates": candidate_totals(rows, case_ids), "trial_coverage": protocol.trial_coverage(records, case_ids)}
    if provider == "mlflow":
        document.update(format="trollm.mlflow-input.v1", rows=rows)
    elif provider == "foundry":
        evaluation, run = foundry_requests(rows, pack["id"])
        coverage_fields = ("case_id", "trial_id", "evidence_id", "evidence_sha256", "candidate", "repeat", "source_kind",
                           "rubric", "ground_truth", "outcome", *PROVENANCE.values())
        coverage = [{key: row[key] for key in coverage_fields if key in row} for row in rows]
        document.update(format="trollm.foundry-input.v1", coverage=coverage, create_evaluation=evaluation, create_run=run)
    else:
        raise ValueError(f"unknown provider: {provider}")

    size = 1  # Final newline. Repeated case text and JSON escaping count on every row.
    for chunk in ENCODER.iterencode(document):
        size += len(chunk.encode("utf-8"))
        if size > MAX_PROJECTION_BYTES:
            raise protocol.EvidenceError("Provider projection exceeds its byte limit.")
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=("foundry", "mlflow"))
    parser.add_argument("pack", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    try:
        pack, digest = protocol.load_pack(args.pack)
        records = protocol.load_records(args.evidence, pack, digest)
        document = project(args.provider, pack, digest, records)
    except protocol.EvidenceError as error:
        parser.exit(1, f"Evidence check failed: {error}\n")
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        parser.exit(1, "Evidence check failed: invalid or unreadable input.\n")
    sys.stdout.writelines(ENCODER.iterencode(document))
    print()


if __name__ == "__main__":
    main()
