#!/usr/bin/env python3
"""Verify the pinned public Summary-30 kit and project factual workload metadata.

The APK uses the internal pinned input-only workload and never bundles the
scoring rubric. This script never fetches a URL or emits answer references.
THIRD_PARTY_NOTICES.md records permission for the pinned notices, prompt and
order. Review permission again before changing the kit revision or inputs.
"""

import argparse
import base64
import hashlib
import json
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[2]
PROFILE = REPO / "crates/trollm-uniffi/src/summary_benchmark/profile.json"
TASKS = PROFILE.with_name("tasks.json")
KIT_REVISION = "5ed6aa0ff6bb7c1200af6cc47ce62422b782d947"
PINS = {
    "protocol/models.json": "f94a97271b6982c56784bdbafd523cb8359f34ca5fb351e5039ccfbe4a5511bc",
    "protocol/tasks30.json": "8906e9484c9f6b881b2ca4d7dd970ec8403022ddecf749bd2ac46437dce735d7",
    "protocol/plan.json": "3eccc58e87b102c311f0da98faff779f608dce5aad8e9dacd5f40cde0cb624bc",
    "protocol/prompt.md": "d6ed691b917c2074a884d221c4c44f70f6ee3e82867aad954b810d94fa353c18",
}
# The I2_S GGUF's embedded template is different from the verified
# Microsoft tokenizer template that the BitNet adapter actually uses.
# See docs/BITNET-PILOT.md for upstream provenance and the message boundary.
BITNET_EFFECTIVE = 'dae57a011117d68afc11906cd5bfe7124df8027a2fcfe5134a7184aaba26fc1b'
LABELS = {
    "bitnet-i2s": "BitNet b1.58 2B4T I2_S",
    "qwen35-2b-q4_0": "Qwen3.5 2B Q4_0",
    "qwen35-2b-q3_k_m": "Qwen3.5 2B Q3_K_M",
    "qwen35-2b-q4_k_m": "Qwen3.5 2B Q4_K_M",
    "granite33-2b-iq3_m": "Granite 3.3 2B Instruct IQ3_M",
    "gemma2-2b-iq3_m": "Gemma 2 2B IT IQ3_M",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def profile_from_page(page):
    match = re.search(rb'<script type="application/json" id="profileKit">(.*?)</script>', page, re.DOTALL)
    if not match:
        raise ValueError("Missing kit manifest")
    embedded = json.loads(match.group(1))
    files = {name: base64.b64decode(embedded[name], validate=True) for name in PINS}
    for name, expected in PINS.items():
        if digest(files[name]) != expected:
            raise ValueError(f"Pinned kit file differs: {name}")
    prompt = files["protocol/prompt.md"]
    if prompt != (REPO / "flows/starters/text-summary/prompts/minimal-summary.md").read_bytes():
        raise ValueError("Existing summary prompt differs from reference kit")
    tasks = {row["id"]: row["input"] for row in json.loads(files["protocol/tasks30.json"])}
    models = []
    for row in json.loads(files["protocol/models.json"]):
        embedded = row["templateSha256"]
        effective = BITNET_EFFECTIVE if row["engine"] == "bitnet" else embedded
        models.append(dict(configId=row["id"], label=LABELS[row["id"]],
                           **{key: row[key] for key in ("engine", "sha256", "sizeBytes", "url")},
                           ggufTemplateSha256=embedded, effectiveTemplateSha256=effective))
    schedule = []
    for row in json.loads(files["protocol/plan.json"]):
        rendered = prompt.replace(b"{{ user_input }}", tasks[row["task"]].encode())
        if digest(rendered) != row["promptSha256"] or len(rendered) != row["promptBytes"]:
            raise ValueError("Rendered prompt differs from reference kit")
        schedule.append(dict(number=row["number"], configId=row["model"], taskId=row["task"],
                             promptSha256=row["promptSha256"], promptBytes=row["promptBytes"]))
    if len(tasks) != 30 or len(models) != 6 or len(schedule) != 180:
        raise ValueError("Unexpected workload cardinality")
    if [row["number"] for row in schedule] != list(range(1, 181)):
        raise ValueError("Unexpected call order")
    if set((row["configId"], row["taskId"]) for row in schedule) != {
            (model, task) for model in LABELS for task in tasks}:
        raise ValueError("Unexpected task/model coverage")
    profile = dict(protocolId="summary-30-v1", profileId="android-phone-v1", kitRevision=KIT_REVISION,
                kitTasksSha256=PINS["protocol/tasks30.json"], kitPlanSha256=PINS["protocol/plan.json"],
                promptSha256=PINS["protocol/prompt.md"], deadlineMs=[60000, 300000],
                settings=dict(contextTokens=4096, maxOutputTokens=2048, maxTotalTokens=4096,
                              temperature=0.2, topP=0.95, threads=4, batchThreads=4,
                              batchTokens=2048, microBatchTokens=512),
                models=models, schedule=schedule)
    return profile, [{"id": task_id, "input": text} for task_id, text in tasks.items()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("page", type=pathlib.Path, help="Saved HTML at the pinned kit revision")
    parser.add_argument("--check", action="store_true", help="Compare the checked-in projection")
    args = parser.parse_args()
    profile, tasks = profile_from_page(args.page.read_bytes())
    for destination, value in ((PROFILE, profile), (TASKS, tasks)):
        encoded = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
        if args.check:
            if destination.read_text() != encoded:
                parser.error(f"{destination.name} differs from the pinned kit projection")
        else:
            destination.write_text(encoded)


if __name__ == "__main__":
    main()
