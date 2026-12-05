"""Portable projection checks with a real Rust checkpoint from the scripted bridge test."""

import copy
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

import model_check


FIXTURE = Path(__file__).with_name("fixtures") / "android-model-check-stub-v1.json"
SCHEMA = Path(__file__).resolve().parents[2] / "schemas/android-model-check.v1.schema.json"


def checkpoint():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def normal(call, trial, ms):
    call.update(ms=ms)
    timing = call["diagnostics"]
    timing.update(prefillMs=ms // 2, generationMs=ms // 4)
    timing["settings"].update(engine="llama.cpp", configuredContextTokens=3072)
    call["modelIo"]["response"] = {"sha256": trial["referenceSha256"], "utf8Bytes": trial["referenceUtf8Bytes"]}
    trial["outcome"] = "exact"


class ModelCheckTest(unittest.TestCase):
    def test_legacy_does_not_need_assets_and_invalid_presence_fails(self):
        self.assertIsNone(model_check.checked({"models": [], "modelCalls": []}))
        value = checkpoint()
        value["modelCheck"] = None
        with self.assertRaises(ValueError):
            model_check.checked(value)

    def test_actual_rust_stub_scope_and_schema(self):
        value = checkpoint()
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema)
        validator.validate(value["modelCheck"])
        verified = model_check.checked(value)
        validator.validate(verified)
        self.assertEqual(verified["outcomes"]["unverified"], 7)
        self.assertEqual(verified["trials"][0]["phase"], "first-worker-call")
        self.assertIsNone(verified["loadReceiptSeq"])
        self.assertIsNone(verified["modelSizeBytes"])
        self.assertEqual(value["modelCheck"]["modelSizeBytes"], 4)

    def test_forgeries_fail_closed(self):
        mutations = [
            lambda value: value.update(installationSha256="a" * 64),
            lambda value: value.update(omittedReceipts=1),
            lambda value: value["modelCheck"].update(extraMetric=123),
            lambda value: value["modelCheck"]["limits"].update(callTimeoutS=36),
            lambda value: value["modelCheck"]["outcomes"].update(exact=False),
            lambda value: value["modelCheck"]["trials"][0].update(referenceSha256="a" * 64),
            lambda value: value["modelCheck"]["trials"][0].update(referenceUtf8Bytes=17),
            lambda value: value["modelCheck"]["trials"][0].update(outcome="exact"),
            lambda value: value["modelCheck"]["trials"][1].update(phase="retained-model"),
            lambda value: value["modelCheck"]["retainedByCase"]["delivery"].update(successfulCalls=1),
            lambda value: value["modelCalls"][1].update(seq=value["modelCalls"][0]["seq"]),
            lambda value: value["modelCalls"][0].update(taskRefSha256="b" * 64),
            lambda value: value["modelCalls"][0]["modelIo"]["response"].update(sha256="raw prompt"),
        ]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                value = checkpoint()
                mutate(value)
                with self.assertRaises(ValueError):
                    model_check.checked(value)

    def test_median_missing_duplicate_and_distinct_finish_causes(self):
        value = checkpoint()
        check, calls = value["modelCheck"], value["modelCalls"]
        initial, delivery1, fit1, delivery2, fit2, delivery3, fit3 = calls
        trial0, trial1, trial2, trial3, trial4, trial5, trial6 = check["trials"]
        normal(initial, trial0, 44)
        initial["diagnostics"].update(loadMs=12, weightVerifyMs=18)
        check["loadReceiptSeq"] = initial["seq"]
        for call, trial, ms in ((delivery1, trial1, 7), (delivery2, trial3, 9), (delivery3, trial5, 100)):
            normal(call, trial, ms)
            trial["phase"] = "retained-model"
        delivery2["modelIo"]["response"]["utf8Bytes"] = 1
        trial3["outcome"] = "different"
        delivery3.update(finishReason="length", trialOutcome="error", tokensOut=32)
        trial5["outcome"] = "length"
        duplicate = copy.deepcopy(fit1)
        duplicate.update(seq=fit1["seq"] + 1, eventSha256="f" * 64)
        trial2["outcome"] = "unverified"
        fit2.update(failed=True, finishReason=None, trialOutcome="error")
        fit2["modelIo"]["response"] = {"utf8Bytes": None, "sha256": None}
        trial4["outcome"] = "error"
        calls.insert(3, duplicate)
        calls.remove(fit3)
        trial6.update(receiptSeq=None, outcome="missing")
        check["outcomes"].update(exact=2, different=1, error=1, length=1, missing=1, unverified=1)
        check["retainedByCase"]["delivery"] = {
            "successfulCalls": 2,
            "callMs": {"n": 2, "min": 7, "median": 8, "max": 9},
            "prefillMs": {"n": 2, "min": 3, "median": 3.5, "max": 4},
            "decodeMs": {"n": 2, "min": 1, "median": 1.5, "max": 2},
        }
        verified = model_check.checked(value)
        self.assertEqual(verified["retainedByCase"]["delivery"]["callMs"]["median"], 8)
        self.assertEqual(verified["outcomes"]["missing"], 1)
        self.assertEqual(verified["outcomes"]["unverified"], 1)

    def test_effective_prompt_and_empty_stop_are_required_for_an_exact_score(self):
        changes = [
            lambda call: call.pop("requestPromptSha256"),
            lambda call: call.update(requestPromptSha256="a" * 64),
            lambda call: call.update(requestPromptUtf8Bytes=0),
            lambda call: call["modelIo"].pop("stopSha256"),
            lambda call: call["modelIo"].update(stopSha256=["a" * 64]),
        ]
        for change in changes:
            with self.subTest(change=change):
                value = checkpoint()
                check, call = value["modelCheck"], value["modelCalls"][0]
                normal(call, check["trials"][0], 44)
                call["diagnostics"].update(loadMs=12, weightVerifyMs=18)
                check["loadReceiptSeq"] = call["seq"]
                check["outcomes"].update(exact=1, unverified=6)
                model_check.checked(value)
                change(call)
                with self.assertRaises(ValueError):
                    model_check.checked(value)
                check["trials"][0]["outcome"] = "unverified"
                check["loadReceiptSeq"] = None
                check["outcomes"].update(exact=0, unverified=7)
                self.assertEqual(model_check.checked(value)["outcomes"]["unverified"], 7)

    def test_output_tokens_and_capacity_must_fit_the_native_frame(self):
        value = checkpoint()
        check, calls = value["modelCheck"], value["modelCalls"]
        for call, trial in zip(calls[:5], check["trials"][:5]):
            normal(call, trial, 6)
        calls[0]["tokensOut"] = 33000
        calls[1]["capacity"] = {"contextTokens": 3072, "contextRemaining": 3006, "effectiveMaxTokens": 4}
        calls[2]["tokensOut"] = 0
        calls[3]["tokensOut"] = 0
        calls[3]["modelIo"]["response"] = {"sha256": model_check.digest(b""), "utf8Bytes": 0}
        calls[4].update(finishReason="length", trialOutcome="error", tokensIn=3070, tokensOut=2)
        calls[4]["capacity"] = {"contextTokens": 3072, "contextRemaining": 2, "effectiveMaxTokens": 2}
        check["outcomes"].update(different=1, length=1, unverified=5)
        for trial, outcome in zip(check["trials"][:5], ["unverified", "unverified", "unverified", "different", "length"]):
            trial["outcome"] = outcome
        self.assertEqual(model_check.checked(value)["outcomes"]["exact"], 0)
        check["trials"][0]["outcome"] = "exact"
        with self.assertRaises(ValueError):
            model_check.checked(value)

    def test_cold_resumed_scope_starts_from_observed_call_and_pinned_size(self):
        value = checkpoint()
        check = value["modelCheck"]
        value["resumedWorker"] = True
        del value["modelCalls"][:2]
        for trial in check["trials"][:2]:
            trial.update(outcome="missing", receiptSeq=None, phase="unknown")
        check["trials"][2]["phase"] = "first-worker-call"
        check["outcomes"].update(missing=2, unverified=5)
        _, _, _, pin = model_check.canonical()
        value["models"][0]["modelSha256"] = pin["sha256"]
        check["modelSizeBytes"] = pin["sizeBytes"]
        self.assertEqual(model_check.checked(value)["modelSizeBytes"], pin["sizeBytes"])
        check["modelSizeBytes"] -= 1
        with self.assertRaises(ValueError):
            model_check.checked(value)


if __name__ == "__main__":
    unittest.main()
