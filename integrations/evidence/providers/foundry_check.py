#!/usr/bin/env python3
"""Exercise the official Evals client against an in-memory HTTP transport."""

import argparse
import json
import sys
from pathlib import Path

from proof_files import canonical_digest, load_document

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "integrations" / "evidence" / "examples"
sys.path.insert(0, str(ROOT))
from integrations.evidence import protocol, providers


def check(document, pack_path=EXAMPLES / "cases.json", evidence_path=EXAMPLES / "observations.jsonl"):
    pack, digest = protocol.load_pack(pack_path)
    records = protocol.load_records(evidence_path, pack, digest)
    expected_input = providers.project("foundry", pack, digest, records)
    if canonical_digest(document) != canonical_digest(expected_input):
        raise ValueError("projection differs from the selected pack and observations")

    import httpx
    from openai import APIStatusError, OpenAI
    from openai import __version__ as sdk_version
    from openai.types.eval_create_params import EvalCreateParams
    from openai.types.evals.run_create_params import RunCreateParams
    from pydantic import TypeAdapter

    captured = []

    def capture(request):
        captured.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(418, json={"error": {"message": "offline request captured"}})

    def check_params(kind, value):
        adapter = TypeAdapter(kind)
        checked = adapter.validate_json(json.dumps(value), strict=True)
        if json.loads(adapter.dump_json(checked)) != value:
            raise ValueError("payload differs from the Evals SDK parameter schema")

    check_params(EvalCreateParams, document["create_evaluation"])
    expected = [("POST", "/api/projects/synthetic/openai/v1/evals", document["create_evaluation"])]
    with OpenAI(api_key="example-offline", base_url="https://foundry.invalid/api/projects/synthetic/openai/v1",
                http_client=httpx.Client(transport=httpx.MockTransport(capture)), max_retries=0) as client:
        requests = [(client.evals.create, document["create_evaluation"])]
        if document["create_run"] is not None:
            check_params(RunCreateParams, document["create_run"])
            expected.append(("POST", "/api/projects/synthetic/openai/v1/evals/eval-offline/runs", document["create_run"]))
            requests.append((client.evals.runs.create, {"eval_id": "eval-offline", **document["create_run"]}))
        for endpoint, arguments in requests:
            try:
                endpoint(**arguments)
            except APIStatusError as error:
                if error.status_code != 418:
                    raise
    if captured != expected:
        raise ValueError("SDK requests differ from the projected endpoint, method or payload")
    sent = len(captured[1][2]["data_source"]["source"]["content"]) if len(captured) == 2 else 0
    return {"transport": "in-memory", "openai_sdk": sdk_version, "requests_checked": len(captured),
            "attempts": len(expected_input["coverage"]), "answered": sent}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projection", type=Path)
    parser.add_argument("--pack", type=Path, default=EXAMPLES / "cases.json")
    parser.add_argument("--evidence", type=Path, default=EXAMPLES / "observations.jsonl")
    args = parser.parse_args()
    try:
        result = check(load_document(args.projection), args.pack, args.evidence)
    except Exception as error:
        parser.exit(1, f"Foundry request check failed ({type(error).__name__}). Check the projection and optional SDK.\n")
    print(json.dumps(result, sort_keys=True))
