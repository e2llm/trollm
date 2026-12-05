#!/usr/bin/env python3
"""Send one explicitly reviewed, verified worker archive to an existing private MLflow run."""

import argparse
import json
from pathlib import Path
import re
import stat
import sys

import worker

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts/android"))
import verify_segment_archive as archive  # noqa: E402


def deliver(manifest_path, reviewed_sha, target, remote_id, state_dir, approved):
    require = worker.protocol.require
    require(approved and worker.protocol.is_digest(reviewed_sha), "Approve the exact worker manifest before sharing.")
    require(isinstance(remote_id, str) and re.fullmatch(r"[a-f0-9]{32}", remote_id), "Select an existing MLflow run ID.")
    manifest, _, _ = archive.read_verified_archive(manifest_path)
    raw = archive.read_bounded(manifest_path, archive.MAX_MANIFEST)
    require(archive.sha(raw) == reviewed_sha and archive.document(raw) == manifest,
            "The worker manifest differs from the reviewed file.")
    exp = target.client.get_experiment_by_name(target.experiment_name)
    require(exp and exp.lifecycle_stage == "active", "The selected experiment is unavailable.")
    run = target.client.get_run(remote_id)
    require(run.info.run_id == remote_id and run.info.experiment_id == exp.experiment_id
            and run.info.lifecycle_stage == "active", "Run is outside the selected active experiment.")
    root = worker.tracking_artifact_path(run.info.artifact_uri).rstrip("/")
    allowed = target.artifact_root.rstrip("/")
    require(root and (not allowed or root == allowed or root.startswith(allowed + "/")),
            "Run is outside the approved artifact store.")
    namespace = root + "/trollm-diagnostics/" + reviewed_sha
    key = worker.sha(worker.protocol.canonical([target.uri, target.workspace, exp.experiment_id, remote_id, namespace]))
    state_dir.mkdir(mode=0o700, exist_ok=True)
    require(not state_dir.is_symlink() and state_dir.is_dir() and not stat.S_IMODE(state_dir.stat().st_mode) & 0o077,
            "Choose an owner-only state directory.")
    parts = [(p["file"], p["bytes"], p["sha256"]) for s in manifest["streams"].values() for p in s["parts"]]
    parts.sort()
    parts.append(("manifest.json", len(raw), reviewed_sha))
    state = state_dir / (key + ".json")
    with worker.exclusive(state_dir / (key + ".lock")) as acquired:
        require(acquired, "Another delivery owns this worker and destination.")
        prior = worker.load(state, archive.MAX_MANIFEST)[0] if state.exists() else {"files": {}}
        require(set(prior) == {"files"} and isinstance(prior["files"], dict), "Invalid local delivery state.")
        for name, size, digest in parts:
            data = archive.read_bounded(manifest_path.parent / name, archive.MAX_PART)
            require(len(data) == size and worker.sha(data) == digest, "Reviewed file changed.")
            receipt = prior["files"].get(name)
            require(receipt in (None, "writing", "verified"), "Invalid local file delivery state.")
            found = target.proxy.transfer(namespace, name=name, limit=archive.MAX_PART)
            if found is None:
                require(receipt is None, "A previously attempted file is absent. Reconcile its remote write before resuming.")
                prior["files"][name] = "writing"
                worker.atomic_json(state, prior)
                target.proxy.transfer(namespace, data, name=name, limit=archive.MAX_PART)
                found = target.proxy.transfer(namespace, name=name, limit=archive.MAX_PART)
            require(found is not None and worker.sha(found) == digest, "Remote file differs from the reviewed bytes.")
            if receipt != "verified":
                prior["files"][name] = "verified"
                worker.atomic_json(state, prior)
    return {"manifestSha256": reviewed_sha, "runId": remote_id, "verifiedFiles": len(parts),
            "artifactPath": "trollm-diagnostics/" + reviewed_sha}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--mlflow-run", required=True)
    parser.add_argument("--state", required=True, type=Path, help="Private directory kept across attempts")
    parser.add_argument("--share-reviewed-files", required=True, action="store_true")
    args = parser.parse_args()
    try:
        result = deliver(args.manifest, args.manifest_sha256, worker.mlflow_from_environment(),
                         args.mlflow_run, args.state, args.share_reviewed_files)
        print(json.dumps(result, sort_keys=True))
    except worker.protocol.EvidenceError as error:
        parser.exit(1, str(error) + "\n")
    except Exception:
        parser.exit(1, "Unable to verify the receiver or complete the reviewed file delivery. Keep the local state.\n")


if __name__ == "__main__":
    main()
