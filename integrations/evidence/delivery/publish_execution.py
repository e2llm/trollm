#!/usr/bin/env python3
"""Publish a reviewed numerical execution archive to the configured MLflow experiment."""

import argparse
import logging
from pathlib import Path

import worker
from worker import execution_metrics, protocol


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="reviewed whole-run execution metrics JSON")
    parser.add_argument("--state-dir", type=Path, required=True,
                        help="durable owner-private directory shared by all writers to the experiment")
    args = parser.parse_args()
    try:
        with protocol.local_file(args.archive, execution_metrics.MAX_BYTES) as stream:
            raw = stream.read(execution_metrics.MAX_BYTES + 1)
        evidence = execution_metrics.check_wire(raw)
    except (OSError, ValueError, RecursionError):
        parser.exit(1, "Could not verify a numerical whole-run execution archive.\n")

    logging.disable(logging.CRITICAL)
    try:
        args.state_dir.mkdir(mode=0o700, exist_ok=True)
        digest = worker.sha(raw)
        phase, run_id = worker.publish_execution(args.state_dir, digest, evidence, worker.mlflow_from_environment())
    except worker.ExecutionContextError as error:
        parser.exit(1, f"{error}\n")
    except worker.ExecutionConflict as error:
        parser.exit(1, f"Execution metrics conflict. {error}\n")
    except Exception:
        parser.exit(1, "Execution publication is incomplete. Check the MLflow configuration and retain the writer state directory.\n")
    if phase == "busy":
        parser.exit(1, "Another writer has locked this execution. Retry with the same state directory.\n")
    if phase != "completed":
        parser.exit(1, "Publication is fenced pending positive MLflow readback. Retry with the same state directory.\n")
    print(protocol.canonical({"archiveSha256": digest, "executionSha256": evidence["executionSha256"],
                              "remoteId": run_id, "status": phase}).decode("utf-8"))


if __name__ == "__main__":
    main()
