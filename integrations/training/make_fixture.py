#!/usr/bin/env python3
"""Write consented synthetic records for a dataset handoff check."""

import argparse
from pathlib import Path

from contract import APPROVAL_FORMAT, PREPARATION_CONSENT, encoded, private_file, sha

# These fictional scenarios and their rule-based labels are authored test data.
# Each scenario gets a whole independent run and never crosses the split.
SCENARIOS = {
    "train": [
        ("materials", "packaging area", "return bin", "metal", "glass"),
        ("transport", "loading zone", "parking permit", "north", "south"),
        ("labels", "equipment room", "inventory label", "green", "blue"),
        ("packing", "dispatch station", "packing insert", "foam", "paper"),
        ("catalog", "library", "receipt language", "English", "French"),
        ("layouts", "office", "cover layout", "plain", "grid"),
    ],
    "test": [
        ("parking", "conference center", "room floor", "level-2", "level-3"),
        ("accessibility", "community studio", "door type", "automatic", "manual"),
        ("services", "main reception", "queue type", "priority", "regular"),
    ],
}


def make(root):
    root.mkdir(mode=0o700)
    runs = []
    for split, scenarios in SCENARIOS.items():
        for scenario, place, field, desired, other in scenarios:
            run_id = "synthetic-" + scenario
            samples = []
            labels = []
            patterns = [(desired, other, "A"), (other, desired, "B"), (other, other, "ASK")]
            for index, (left, right, label) in enumerate(patterns, start=1):
                case_id = f"decision-{index}"
                prompt = (
                    f"Classify this fictional request for the {place}. Required {field}: {desired}.\n"
                    f"Record A lists {left}. Record B lists {right}.\n"
                    "Return 'A' when only record A matches or 'B' when only B matches. "
                    "Return 'ASK' when both match or neither matches."
                )
                samples.append({"id": case_id, "prompt": prompt})
                labels.append({"caseId": case_id, "scenario": scenario, "label": label, "reviewed": True})
            source = encoded({"format": "trollm.reviewed-training-candidates.v1", "runId": run_id, "cases": samples})
            name = run_id + ".json"
            private_file(root / name, source)
            runs.append({
                "runId": run_id, "split": split,
                "source": {"reviewedCandidates": {"path": name, "sha256": sha(source)}},
                "selections": labels,
            })
    approval = {"format": APPROVAL_FORMAT,
                "consent": {PREPARATION_CONSENT: True, "reference": "authored-synthetic-fixture"}, "runs": runs}
    private_file(root / "approval.json", encoded(approval))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    make(parser.parse_args().output)
