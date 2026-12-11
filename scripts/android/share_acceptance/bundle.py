#!/usr/bin/env python3
"""Generate a tiny synthetic text-sharing bundle for the Android stub APK."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from make_smoke_bundle import EXPECTED_REPORT, fixture_files, json_bytes
from make_starter_bundles import encode_bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    directory = args.directory
    directory.mkdir(parents=True, exist_ok=True)
    flow_id = "android-share-text-fixture"
    title = "Synthetic share report"
    model = b"GGUF-trollm-android-sharing-stub-fixture-v1"
    model_sha = hashlib.sha256(model).hexdigest()
    source = fixture_files()
    plan = json.loads(source["android-smoke.flow.yaml"])
    registry = json.loads(source["android-smoke.tasks.yaml"])
    plan["id"] = registry["id"] = flow_id
    plan["models"] = {"acceptance": {"ctx": 2048}}
    registry["tasks"]["smoke-report"]["model"] = "acceptance"
    setup = json_bytes({
        "format": "trollm.flow-setup.v2",
        "title": title,
        "input": {"label": "Synthetic passage"},
        "models": {
            "acceptance": {"ctx": 2048, "label": "Stub model marker", "sha256": model_sha,
                "sizeBytes": len(model), "url": f"urn:sha256:{model_sha}"},
        },
        "sharing": {"version": 1, "receive": [
            {"as": "text", "input": "$text", "maxItems": 1, "maxBytes": 1024, "mimeTypes": ["text/plain"]},
        ], "send": [{"source": "report", "mimeType": "text/plain"}]},
    })
    plan["setup"] = {"path": "setup.json", "sha256": hashlib.sha256(setup).hexdigest()}
    entry, task_file = f"{flow_id}.flow.yaml", f"{flow_id}.tasks.yaml"
    flow = json_bytes(plan)
    bundle = encode_bundle({
        entry: flow, task_file: json_bytes(registry), "setup.json": setup,
        "prompts/smoke.md": source["prompts/smoke.md"],
    }, entry, task_file)
    (directory / f"{flow_id}.tar").write_bytes(bundle)
    (directory / "acceptance.gguf").write_bytes(model)
    print(json.dumps({"title": title, "flowId": flow_id, "flowSha256": hashlib.sha256(flow).hexdigest(),
        "modelSha256": model_sha, "expectedReport": EXPECTED_REPORT}))


if __name__ == "__main__":
    main()
