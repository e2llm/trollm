#!/usr/bin/env python3
"""Store an exact evidence archive or explicitly enqueue one downstream delivery."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import ssl
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, Request, build_opener

import worker
import execution_metrics
import frozen_metrics
import phase_metrics
import protocol


def receipt(method, url, data, token, ca_file, statuses):
    context = ssl.create_default_context(cafile=ca_file)
    opener = build_opener(worker.NoRedirect(), HTTPSHandler(context=context))
    request = Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {token}",
    })
    with opener.open(request, timeout=30) as response:
        protocol.require(response.status in statuses, "Unexpected receiver status.")
        raw = response.read(4097)
    protocol.require(len(raw) <= 4096, "Receiver acknowledgement exceeds bound.")
    return protocol.document(raw)


def bearer():
    path = os.environ["TROLLM_EVIDENCE_RECEIVER_TOKEN_FILE"]
    with protocol.local_file(Path(path).resolve(strict=True), 513) as stream:
        secret = stream.read(514).decode("ascii").rstrip("\n")
    protocol.require(1 <= len(secret) <= 512 and re.fullmatch(r"[A-Za-z0-9._~+/-]+={0,4}", secret),
                     "Invalid receiver bearer token.")
    return secret


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receiver", required=True, help="operator-selected HTTPS address")
    parser.add_argument("--ca-file", help="optional PEM bundle for the configured receiver")
    commands = parser.add_subparsers(dest="command", required=True)
    upload = commands.add_parser("store")
    upload.add_argument("archive", type=Path, help="reviewed JSON archive")
    numeric = upload.add_mutually_exclusive_group()
    numeric.add_argument("--phase-metrics-only", action="store_true",
                        help="require a numerical Android phase archive before sending")
    numeric.add_argument("--session-metrics-only", action="store_true",
                         help="require a numerical frozen-session archive before sending bytes")
    numeric.add_argument("--execution-metrics-only", action="store_true",
                         help="require a numerical whole-run execution archive before sending bytes")
    queue = commands.add_parser("queue")
    queue.add_argument("sha256", help="digest of a previously stored archive")
    queue.add_argument("target", choices=("mlflow", "evalhub", "evalhub-recorded"))
    queue.add_argument("--include-reviewed-content", action="store_true",
                       help="explicitly authorize a reviewed diagnostic content artifact for MLflow")
    progress = commands.add_parser("status", help="read the authenticated delivery state")
    progress.add_argument("sha256")
    progress.add_argument("target", choices=("mlflow", "evalhub", "evalhub-recorded"))
    progress.add_argument("--include-reviewed-content", action="store_true")
    args = parser.parse_args()
    try:
        destination = worker.https_endpoint(args.receiver)
        if args.command == "store":
            document, data = worker.load(args.archive, worker.MAX_EVIDENCE)
            if document.get("scope") == "diagnostic_model_receipts_and_local_trace":
                parser.exit(1, "This is the full local phase report. Use --metrics-output to prepare a numerical archive.\n")
            if (document.get("scope") == "frozen_model_calls_and_local_trace"
                    or document.get("format") in ("trollm.frozen-call-results.v1", "trollm.frozen-call-comparison.v1",
                                                  "trollm.frozen-calls.v1")):
                parser.exit(1, "This is a local frozen replay file. Use frozen.py score --session-metrics to prepare a numerical archive.\n")
            if args.phase_metrics_only and document.get("format") != phase_metrics.FORMAT:
                parser.exit(1, "Expected a numerical Android phase archive. Check the selected file.\n")
            if args.session_metrics_only and document.get("format") != frozen_metrics.FORMAT:
                parser.exit(1, "Expected a numerical frozen-session archive. Check the selected file.\n")
            if args.execution_metrics_only and document.get("format") != execution_metrics.FORMAT:
                parser.exit(1, "Expected a numerical whole-run execution archive. Check the selected file.\n")
            if document.get("format") == execution_metrics.FORMAT:
                try:
                    execution_metrics.check_wire(data)
                except protocol.EvidenceError as error:
                    parser.exit(1, f"Invalid local execution metrics archive. {error}\n")
            if document.get("format") == frozen_metrics.FORMAT:
                protocol.require(len(data) <= frozen_metrics.MAX_BYTES, "Frozen session metrics archive exceeds its limit.")
                frozen_metrics.validate(document)
            if document.get("format") == phase_metrics.FORMAT:
                try:
                    phase_metrics.check_wire(data)
                    phase_metrics.validate(document)
                except protocol.EvidenceError as error:
                    parser.exit(1, f"Invalid local phase metrics archive. {error}\n")
            digest = hashlib.sha256(data).hexdigest()
            result = receipt("PUT", f"{destination}/v1/evidence/{digest}", data, bearer(), args.ca_file, (200, 201))
            protocol.require(result.get("sha256") == digest and result.get("status") == "stored",
                             "Receiver did not verify the archive digest.")
        elif args.command == "status":
            digest = args.sha256
            protocol.require(protocol.is_digest(digest) and (args.target == "mlflow" or not args.include_reviewed_content),
                             "Invalid delivery selection.")
            suffix = "?includeReviewedContent=true" if args.include_reviewed_content else ""
            result = receipt("GET", f"{destination}/v1/evidence/{digest}/deliveries/{args.target}{suffix}",
                             None, bearer(), args.ca_file, (200,))
            protocol.fields(result, ("sha256","target","status"), ("remoteId","reasonCode"))
            protocol.require(result["sha256"]==digest and result["target"]==args.target and
                             result["status"] in ("queued","creating","fenced","accepted","completed","blocked","error"),
                             "Unexpected delivery status.")
            if "reasonCode" in result:
                protocol.require(result['reasonCode'] in ('invalid-evidence', 'target-unavailable', 'execution-conflict'), 'Unexpected reason code.')
            if "remoteId" in result:
                protocol.require(worker.REMOTE_ID.fullmatch(result["remoteId"]), "Unexpected remote identifier.")
            print(protocol.canonical(result).decode("utf-8"))
            return
        else:
            digest = args.sha256
            protocol.require(protocol.is_digest(digest) and (args.target == "mlflow" or not args.include_reviewed_content),
                             "Invalid delivery selection.")
            data = protocol.canonical({"includeReviewedContent": args.include_reviewed_content})
            result = receipt("POST", f"{destination}/v1/evidence/{digest}/deliveries/{args.target}",
                             data, bearer(), args.ca_file, (200, 202))
            protocol.require(result.get("sha256") == digest and result.get("status") == "accepted"
                             and result.get("target") == args.target, "Receiver did not verify the delivery request.")
        print(digest)
    except HTTPError as error:
        parser.exit(1, f"Receiver declined the request (HTTP {error.code}).\n")
    except (KeyError, OSError, ValueError):
        parser.exit(1, "Could not verify receiver acknowledgement. Check the configured receiver and selection.\n")


if __name__ == "__main__":
    main()
