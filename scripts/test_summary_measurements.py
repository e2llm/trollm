"""Validate the versioned exchange fixture independently of Android or Camp."""
import copy
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "schemas/fixtures/summary-measurements.v1.json"
PROFILE = ROOT / "crates/trollm-uniffi/src/summary_benchmark/profile.json"


def read(path):
    return json.loads(path.read_bytes())


class SummaryMeasurements(unittest.TestCase):
    def setUp(self):
        schema = read(ROOT / "schemas/summary-measurements.v1.schema.json")
        Draft202012Validator.check_schema(schema)
        self.validator = Draft202012Validator(schema)
        self.profile = read(PROFILE)
        self.doc = read(FIXTURE)

    def check(self, doc):
        self.validator.validate(doc)
        position, attempt = 0, 1
        for row in doc["attempts"]:
            self.assertLess(position, len(self.profile["schedule"]))
            spec = self.profile["schedule"][position]
            for key in ("number", "configId", "taskId"):
                self.assertEqual(row[key], spec[key])
            self.assertEqual(row["attemptNumber"], attempt)
            if row["outcome"] in ("interrupted", "blocked"):
                attempt += 1
            else:
                position += 1
                attempt = 1
        self.assertLessEqual(len(json.dumps(doc).encode()), 2 * 1024 * 1024)

    def test_shared_example_and_full_schedule(self):
        self.check(self.doc)
        row = self.doc["attempts"][1]
        cells = self.profile["schedule"]
        self.assertEqual(len(cells), 180)
        self.assertEqual(len({(r["configId"], r["taskId"]) for r in cells}), 180)
        full = [dict(row, number=s["number"], configId=s["configId"], taskId=s["taskId"],
                     attemptNumber=1) for s in cells]
        self.check(dict(self.doc, attempts=full))

    def test_denies_private_and_unknown_fields_at_all_levels(self):
        for extra in ["text", "answer", "responseSha256", "prompt", "userId", "serial", "trace", "notes"]:
            for level in ["top", "device", "attempt"]:
                d = copy.deepcopy(self.doc)
                target = {"top": d, "device": d["device"], "attempt": d["attempts"][0]}[level]
                target[extra] = "private marker"
                self.assertFalse(self.validator.is_valid(d), (extra, level))

    def test_types_and_finish_are_strict(self):
        for key, value in (("elapsedMs", -1), ("batteryBefore", 101), ("thermalBefore", 7),
                           ("finish", "stop"), ("attemptNumber", 0), ("outputTokens", 2.5),
                           ("generationMs", True), ("outcome", "running"), ("taskId", "T31")):
            d = copy.deepcopy(self.doc)
            d["attempts"][0][key] = value
            self.assertFalse(self.validator.is_valid(d), key)

    def test_repeated_terminal_and_changed_order_are_incompatible(self):
        rows = self.doc["attempts"]
        for bad in (rows[:2] + [rows[1]], rows[1:], [rows[2]], [rows[0], rows[2]]):
            with self.assertRaises(AssertionError):
                self.check(dict(self.doc, attempts=bad))


class SummaryMeasurementsV2(SummaryMeasurements):
    def setUp(self):
        super().setUp()
        self.legacy = self.validator
        schema = read(ROOT / "schemas/summary-measurements.v2.schema.json")
        Draft202012Validator.check_schema(schema)
        self.validator = Draft202012Validator(schema)
        self.doc = read(ROOT / "schemas/fixtures/summary-measurements.v2.json")

    def test_old_and_new_formats_are_disjoint_and_preserve_workload(self):
        before = read(FIXTURE)
        self.assertFalse(self.legacy.is_valid(self.doc))
        self.assertFalse(self.validator.is_valid(before))
        self.assertFalse(self.validator.is_valid(dict(self.doc, versionCode=94)))
        self.assertFalse(self.legacy.is_valid(dict(self.doc, format=before["format"])))
        self.assertFalse(self.validator.is_valid(dict(before, format=self.doc["format"])))
        for name in ("profileId", "protocolId", "deadlineMs", "attempts"):
            self.assertEqual(self.doc[name], before[name])

    def test_hardware_keys_are_required_even_when_unknown(self):
        for name in ("manufacturer", "model", "socManufacturer", "socModel"):
            missing = dict(self.doc["device"])
            del missing[name]
            self.assertFalse(self.validator.is_valid(dict(self.doc, device=missing)))
            for bad in ("", "Unknown", "bad\nname", "trailing ", " leading", "text\u202e", "x" * 129, 5):
                self.assertFalse(self.validator.is_valid(dict(self.doc, device={**missing, name: bad})))
            self.check(dict(self.doc, device={**missing, name: None}))


if __name__ == "__main__":
    unittest.main()
