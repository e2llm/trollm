#!/usr/bin/env python3
"""Build train/test JSONL from explicitly consented and reviewed local inputs."""

import argparse
from collections import Counter
import io
from pathlib import Path
import sys

from contract import (
    APPROVAL_FORMAT, MAX_APPROVAL, MAX_DATASET, MAX_LABEL, MAX_PROMPT, MAX_ROWS, MAX_RUNS, PREPARATION_CONSENT, SPLITS,
    SplitGuard, TrainingError, bounded, canonical_prompt, document, encoded, fields,
    fingerprint, identifier, private_file, require, sha, text,
)

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "integrations/evidence")]
from protocol import write_new_private  # noqa: E402
from run_evidence import (  # noqa: E402
    MAX_CAPTURE_FILE, MAX_JOURNAL, EvidenceError, check_io, coverage, read_capture_bytes,
)

EXCLUSION_REASONS = ("duplicate", "insufficient-evidence", "label-uncertain", "out-of-scope", "privacy")
RUN_FIELDS = {"runId", "split", "source", "selections"}


def pinned(root, reference, maximum):
    fields(reference, ("path", "sha256"))
    path = text(reference["path"], 4096)
    raw = bounded(root / path, maximum)
    require(sha(raw) == reference["sha256"], "Approved source fingerprint mismatch.")
    return raw


def captured(root, source, run_id, chosen, rejected):
    journal = pinned(root, source["journal"], MAX_JOURNAL)
    capture = pinned(root, source["capture"], MAX_CAPTURE_FILE)
    info = read_capture_bytes(capture)
    receipt = coverage(io.BytesIO(journal), info)
    require(info[0] == run_id and receipt["runStartRecords"] == 1
            and receipt["sequenceDiscontinuities"] == 0
            and receipt["verifiedRequests"] == receipt["suppliedCases"],
            "Capture must match a contiguous main journal with full request receipts.")
    prompts = {case["eventSeq"]: case["request"] for case in document(capture)["calls"]}
    allowed = {}
    for line in journal.split(b"\n"):
        if not line.strip():
            continue
        event = document(line)
        key = str(event["seq"])
        if key in chosen:
            req = prompts.get(event["seq"])
            require(req and event["type"] == "model_call" and event.get("slot") == "reasoner"
                    and req["grammarGbnf"] is None, "Selected call must be a verified prose reasoner request.")
            allowed[key] = text(req["prompt"], MAX_PROMPT)
        if key in rejected:
            require(event["type"] == "model_call" and isinstance(event.get("slot"), str)
                    and event["slot"] and "modelIo" in event, "Excluded case lacks a recorded model event.")
            check_io(event)
            rejected[key].update(evidenceBasis="native-main-journal-model-io", eventSha256=sha(line.removesuffix(b"\r")))
    require(allowed.keys() == chosen.keys()
            and all("evidenceBasis" in case for case in rejected.values()), "Approved call was not found.")
    return allowed, {"kind": "verified-capture", "journalSha256": sha(journal), "captureSha256": sha(capture)}


def reviewed(root, source, run_id, selected):
    raw = pinned(root, source["reviewedCandidates"], MAX_DATASET)
    candidates = fields(document(raw), ("format", "runId", "cases"))
    require(candidates["format"] == "trollm.reviewed-training-candidates.v1"
            and candidates["runId"] == run_id and isinstance(candidates["cases"], list)
            and 0 < len(candidates["cases"]) <= MAX_ROWS, "Reviewed candidate file is invalid.")
    prompts = {}
    for candidate in candidates["cases"]:
        fields(candidate, ("id", "prompt"))
        key = identifier(candidate["id"])
        require(key not in prompts, "Duplicate reviewed candidate.")
        prompts[key] = text(candidate["prompt"], MAX_PROMPT)
    require(set(selected) <= prompts.keys(), "Approved reviewed candidate was not found.")
    return prompts, {"kind": "reviewed-candidates", "candidateFileSha256": sha(raw)}


def load_approval(path):
    raw = bounded(path, MAX_APPROVAL)
    approval = fields(document(raw), ("format", "consent", "runs"))
    if approval["format"] == APPROVAL_FORMAT:
        consent_field = PREPARATION_CONSENT
    elif approval["format"] == "trollm.training-approval.v1":
        consent_field = "localTraining"
    else:
        raise TrainingError("Unsupported dataset approval format.")
    consent = fields(approval["consent"], (consent_field, "reference"))
    require(consent[consent_field] is True, "Explicit consent for local dataset preparation is required.")
    text(consent["reference"], 256)
    runs = approval["runs"]
    require(isinstance(runs, list) and 2 <= len(runs) <= MAX_RUNS, "A bounded multi-run approval is required.")
    return raw, runs


def prepare(runs, root):
    guard = SplitGuard()
    sources = {}
    decisions = {}
    rows = {split: [] for split in SPLITS}
    decision_count = 0
    for run in runs:
        require(isinstance(run, dict) and set(run) in (RUN_FIELDS, RUN_FIELDS | {"exclusions"}),
                "Unexpected JSON fields.")
        run_id = identifier(run["runId"])
        split = run["split"]
        selections = run["selections"]
        exclusions = run.get("exclusions", [])
        require(run_id not in decisions and split in SPLITS and isinstance(selections, list)
                and isinstance(exclusions, list), "Invalid run grouping or selection count.")
        run_count = len(selections) + len(exclusions)
        require(0 < run_count <= MAX_ROWS - decision_count, "Invalid review decision count.")
        decision_count += run_count
        chosen = {}
        for case in selections:
            fields(case, ("caseId", "scenario", "label", "reviewed"))
            case_id = identifier(case["caseId"])
            require(case_id not in chosen and case["reviewed"] is True, "Each selected case requires explicit review.")
            identifier(case["scenario"])
            text(case["label"], MAX_LABEL)
            chosen[case_id] = case
        rejected = {}
        for case in exclusions:
            fields(case, ("caseId", "reason"))
            case_id = identifier(case["caseId"])
            require(case_id not in chosen and case_id not in rejected, "Duplicate or conflicting review decision.")
            require(case["reason"] in EXCLUSION_REASONS, "Unknown exclusion reason.")
            rejected[case_id] = {"caseId": case_id, "reason": case["reason"]}
        selected = chosen.keys() | rejected.keys()
        source = run["source"]
        require(isinstance(source, dict), "Invalid approved source.")
        if set(source) == {"journal", "capture"}:
            prompts, origin = captured(root, source, run_id, chosen, rejected)
        elif set(source) == {"androidDiagnostics"}:
            from phone_evidence import collect
            references = source["androidDiagnostics"]
            require(isinstance(references, list) and 0 < len(references) <= MAX_RUNS,
                    "Select a bounded set of phone checkpoints per run.")
            phone_run, prompts, links, workers, exclusions = collect(
                ((pinned(root, ref, MAX_DATASET), root / ref["path"]) for ref in references), excluded=rejected.keys()
            )
            require(phone_run == run_id and chosen.keys() <= prompts.keys() and rejected.keys() <= exclusions.keys(),
                    "A selected phone request is missing or belongs to another run.")
            for seq, case in rejected.items():
                case.update(exclusions[seq])
            origin = {"kind": "android-diagnostic", "workers": workers,
                      "callEvidence": {seq: links[seq] for seq in chosen}}
        else:
            fields(source, ("reviewedCandidates",))
            prompts, origin = reviewed(root, source, run_id, selected)
        review_source = origin
        if origin["kind"] == "android-diagnostic":
            review_source = {"kind": origin["kind"], "workers": [
                {key: worker[key] for key in ("kind", "workerId", "checkpointSha256")} for worker in origin["workers"]
            ]}
            if rejected:
                # Existing approvals retain their original worker inventory.
                accepted_workers = {link["checkpointSha256"] for link in origin["callEvidence"].values()}
                origin["workers"] = [worker for worker in origin["workers"]
                                     if worker["checkpointSha256"] in accepted_workers]
        decisions[run_id] = {"runId": run_id, "split": split, "accepted": len(chosen),
                             "source": review_source, "exclusions": [rejected[key] for key in sorted(rejected)]}
        if chosen:
            sources[run_id] = {"runId": run_id, "split": split, **origin}
        for case_id, case in chosen.items():
            prompt = prompts[case_id]
            label = case["label"]
            row = {"runId": run_id, "caseId": case_id, "scenario": case["scenario"], "prompt": prompt,
                   "promptSha256": fingerprint(prompt), "label": label, "labelSha256": fingerprint(label)}
            guard.observe(split, row)
            rows[split].append(row)
    require(all(rows.values()), "Both training and held-out splits must contain accepted cases.")
    return rows, sources, decisions


def dataset_artifacts(approval_path):
    approval_path = Path(approval_path)
    raw, runs = load_approval(approval_path)
    rows, sources, decisions = prepare(runs, approval_path.parent)
    stats = {}
    contents = {}
    for split, values in rows.items():
        body = b"".join(encoded(row) for row in sorted(values, key=lambda row: (row["runId"], row["caseId"])))
        contents[f"{split}.jsonl"] = body
        stats[split] = {
            "rows": len(values), "sha256": sha(body),
            "distinctPrompts": len({canonical_prompt(row["prompt"]) for row in values}),
            "runs": len({row["runId"] for row in values}), "scenarios": len({row["scenario"] for row in values}),
        }
    require(sum(map(len, contents.values())) <= MAX_DATASET, "Combined dataset exceeds its limit.")
    approval_sha = sha(raw)
    manifest = encoded({"format": "trollm.training-dataset.v1", "approvalSha256": approval_sha,
                        "sources": [sources[run_id] for run_id in sorted(sources)], "splits": stats})
    require(len(manifest) <= MAX_APPROVAL, "Dataset manifest exceeds its byte limit.")
    result = {"manifestSha256": sha(manifest), "splits": stats}
    contents["manifest.json"] = manifest
    return contents, result, approval_sha, decisions


def review_receipt(approval_path, out):
    _, result, approval_sha, decisions = dataset_artifacts(approval_path)
    runs = [decisions[run_id] for run_id in sorted(decisions)]
    excluded = Counter(case["reason"] for run in runs for case in run["exclusions"])
    receipt = {"format": "trollm.training-review-receipt.v1", "approvalSha256": approval_sha, **result,
               "counts": {"accepted": sum(run["accepted"] for run in runs), "excluded": sum(excluded.values()),
                          "excludedByReason": {reason: excluded[reason] for reason in EXCLUSION_REASONS},
                          "unadjudicated": None},
               "runs": runs}
    write_new_private(out, encoded(receipt))


def build(approval_path, out):
    contents, result, _, _ = dataset_artifacts(approval_path)
    out = Path(out)
    out.mkdir(mode=0o700)
    created = []
    try:
        for name, body in contents.items():
            target = out / name
            created.append(target)
            private_file(target, body)
    except OSError:
        for target in created:
            target.unlink(missing_ok=True)
        out.rmdir()
        raise
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--approval", type=Path, help="Reviewed multi-run dataset approval")
    mode.add_argument("--review-receipt", type=Path, metavar="APPROVAL",
                      help="Write a private decision receipt from a reviewed approval")
    mode.add_argument("--draft-from-android", action="store_true", help="Prepare an unapproved local review template")
    parser.add_argument("--train", type=Path, action="append", default=[], metavar="CHECKPOINT_OR_MANIFEST")
    parser.add_argument("--test", type=Path, action="append", default=[], metavar="CHECKPOINT_OR_MANIFEST")
    parser.add_argument("--output", type=Path, required=True, help="New private dataset directory, draft or receipt file")
    args = parser.parse_args()
    try:
        if args.draft_from_android:
            from phone_evidence import draft
            groups = [(split, path) for split in SPLITS for path in getattr(args, split)]
            write_new_private(args.output, encoded(draft(groups, args.output)))
        else:
            require(not args.train and not args.test, "Choose checkpoint files only when drafting from Android.")
            if args.review_receipt:
                review_receipt(args.review_receipt, args.output)
            else:
                print(encoded(build(args.approval, args.output)).decode(), end="")
    except (TrainingError, EvidenceError) as exc:
        parser.exit(1, f"{exc}\n")
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OSError, OverflowError, RecursionError):
        parser.exit(1, "Unable to read approved inputs or write new private output.\n")


if __name__ == "__main__":
    main()
