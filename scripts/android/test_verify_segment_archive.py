import json
from pathlib import Path
import tempfile
import unittest

import verify_segment_archive as verifier


class VerifySegmentArchiveTest(unittest.TestCase):
    run_id = "00000000-1111-4444-8888-111111111111"
    worker = "00000000-2222-4444-8888-222222222222"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.manifest_path = self.directory / "manifest.json"

    def fixture(self, extended=False, redact_one_event=False):
        self.budget = "extended" if extended else "compact"
        groups = {stream: [] for stream in verifier.QUOTAS}
        root_event = {"seq": 1, "runId": self.run_id, "type": "run_started", "ts": 1}
        originals = [verifier.canonical(root_event)]
        for seq in range(2, 122):
            originals.append(verifier.canonical({
                "seq": seq, "runId": self.run_id, "type": "node_entered", "ts": seq, "older": "previous worker",
            }))
        for seq in range(122, 742 if extended else 282):
            prompt = f"Fictional task {seq}" + (" x" * 49152 if extended else "")
            response = "Answer"
            request = {"eventSeq": seq,
                       "request": {"prompt": prompt, "grammarGbnf": None, "maxTokens": 16, "maxDuration": None,
                                   "stop": []}, "responseText": response}
            reply = {"sha256": verifier.digest(response), "utf8Bytes": len(response)}
            model_io = {"maxTokens": 16, "maxDuration": None, "stopSha256": [], "response": reply,
                        "format": "trollm.model-io.v1", "firstSampledTokenMs": None}
            projected = {
                "seq": seq, "requestPromptSha256": verifier.digest(prompt), "requestPromptUtf8Bytes": len(prompt),
                "grammarSha256": None,
                "modelIo": {**model_io, "maxDuration": {"secs": None, "nanos": None}},
            }
            event = {"seq": seq, "runId": self.run_id, "type": "model_call", "ts": seq, "taskRef": "reason",
                     "failed": False, "requestPromptSha256": projected["requestPromptSha256"],
                     "requestPromptUtf8Bytes": len(prompt), "grammarSha256": None, "modelIo": model_io}
            if extended:
                event["detail"] = "x" * 2048
            if redact_one_event and seq == 122:
                event["private"] = "token=made-up-fixture"
            original = verifier.canonical(event)
            originals.append(original)
            stamp = verifier.sha(original)
            projected["eventSha256"] = stamp
            groups["receipts"].append(self.row("receipts", seq, stamp, projected))
            row = self.row("main", seq, stamp, event)
            if redact_one_event and seq == 122:
                row["data"] = event | {"private": "[possible credential withheld]"}
                row["redactedFields"] = 1
            groups["main"].append(row)
            if seq < (218 if extended else 182):
                groups["requests"].append(self.row("requests", seq, verifier.sha(verifier.canonical(request)), request))
        proxy_event = {"seq": 2, "runId": self.run_id, "type": "response_size", "ts": 338}
        proxy_row = verifier.canonical(proxy_event)
        groups["proxy"].append(self.row("proxy", 2, verifier.sha(proxy_row), proxy_event))
        self.main = self.directory / "original-main.jsonl"
        self.main.write_bytes(b"\n".join(originals) + b"\n")
        self.proxy = self.directory / "original-proxy.jsonl"
        self.proxy.write_bytes(verifier.canonical({"seq": 1, "runId": self.run_id, "type": "response_size", "ts": 302})
                               + b"\n" + proxy_row + b"\n")
        self.manifest = {
            "format": verifier.FORMAT, "runId": self.run_id, "workerId": self.worker,
            "flowSha256": "a" * 64, "installationSha256": "b" * 64, "level": "content", "budget": self.budget, "workerState": "interrupted",
            "casePackSha256": None, "models": [],
            "streams": {stream: self.parts(stream, rows, 1 if stream == "proxy" else 121)
                        for stream, rows in groups.items()},
        }
        self.save()

    def row(self, stream, seq, digest, data):
        return {"stream": stream, "seq": seq, "originalSha256": digest, "redactedFields": 0, "data": data}

    def parts(self, stream, entries, boundary):
        parts = []
        groups = []
        current = []
        size = 0
        for row in entries:
            raw = verifier.canonical(row) + b"\n"
            if len(current) == 63 or size + len(raw) > verifier.MAX_PART:
                groups.append(current)
                current, size = [], 0
            current.append((row["seq"], raw))
            size += len(raw)
        if current:
            groups.append(current)
        for index, batch in enumerate(groups, 1):
            name = f"{stream}-{index:03}.jsonl"
            raw = b"".join(row for _, row in batch)
            (self.directory / name).write_bytes(raw)
            parts.append({"file": name, "firstSeq": batch[0][0], "lastSeq": batch[-1][0], "bytes": len(raw),
                          "sha256": verifier.sha(raw), "records": len(batch)})
        return {"firstSequenceExclusive": boundary, "lastObservedSeq": entries[-1]["seq"], "omitted": 0,
                "bytes": sum(p["bytes"] for p in parts), "quotaBytes": verifier.BUDGETS[self.budget][stream], "parts": parts}

    def save(self):
        self.manifest_path.write_text(json.dumps(self.manifest))

    def test_long_scoped_archive_verifies_native_records_and_joins(self):
        self.fixture()
        report = verifier.verify(self.manifest_path, self.main, self.proxy)
        self.assertEqual(report["streams"]["receipts"]["records"], 160)
        self.assertEqual(report["unredactedRequests"], 60)
        self.assertEqual(report["requestsJoinedToReceipts"], 60)
        self.assertEqual(report["verifiedOriginals"], {
            "main": {"full": 160, "fingerprintOnly": 0}, "requests": {"full": 60, "fingerprintOnly": 0},
            "proxy": {"full": 1, "fingerprintOnly": 0},
        })

    def test_extended_budget_exceeds_legacy_eight_mib_capture_limit(self):
        self.fixture(extended=True)
        report = verifier.verify(self.manifest_path, self.main, self.proxy)
        self.assertEqual(report["streams"]["receipts"]["records"], 620)
        self.assertEqual(report["unredactedRequests"], 96)
        self.assertGreater(report["streams"]["main"]["bytes"], verifier.MIB)
        self.assertGreater(report["streams"]["requests"]["bytes"], 8 * verifier.MIB)
        self.assertEqual(report["requestsJoinedToReceipts"], 96)

    def test_preexisting_scope_gap_is_distinct_from_capture_omissions(self):
        self.fixture()
        self.manifest["streams"]["main"]["lastObservedSeq"] += 5
        self.manifest["streams"]["main"]["omitted"] = 2
        self.save()
        report = verifier.verify(self.manifest_path)["streams"]
        self.assertEqual(report["main"]["firstSequenceExclusive"], 121)
        self.assertEqual(report["main"]["lastObservedSeq"], 286)
        self.assertEqual(report["main"]["unknownSequenceGaps"], 3)
        self.assertEqual(report["main"]["omitted"], 2)
        self.assertFalse(report["main"]["contiguous"])
        self.assertIsNone(report["requests"]["unknownSequenceGaps"])
        self.assertIsNone(report["requests"]["contiguous"])

    def test_rejects_corrupt_and_missing_tail(self):
        self.fixture()
        tail = self.directory / "receipts-003.jsonl"
        good = tail.read_bytes()
        tail.write_bytes(good[:-1])
        with self.assertRaisesRegex(verifier.EvidenceError, "incomplete tail"):
            verifier.verify(self.manifest_path)
        tail.unlink()
        with self.assertRaises(FileNotFoundError):
            verifier.verify(self.manifest_path)

    def test_consent_watermarks_and_quota_violation_fail(self):
        self.fixture()
        self.manifest["streams"]["main"]["firstSequenceExclusive"] = 130
        self.save()
        with self.assertRaisesRegex(verifier.EvidenceError, "part metadata"):
            verifier.verify(self.manifest_path)
        self.manifest["streams"]["main"]["firstSequenceExclusive"] = 121
        self.manifest["streams"]["main"]["bytes"] = verifier.MIB + 1
        self.save()
        with self.assertRaisesRegex(verifier.EvidenceError, "stream bounds"):
            verifier.verify(self.manifest_path)

    def replace_first_main(self, setter):
        part = self.manifest["streams"]["main"]["parts"][0]
        path = self.directory / part["file"]
        rows = path.read_bytes().splitlines()
        first = json.loads(rows[0])
        setter(first)
        rows[0] = verifier.canonical(first)
        new = b"\n".join(rows) + b"\n"
        self.manifest["streams"]["main"]["bytes"] += len(new) - part["bytes"]
        part.update(bytes=len(new), sha256=verifier.sha(new))
        path.write_bytes(new)
        self.save()

    def test_rehashed_data_with_unchanged_original_hash_is_not_a_full_match(self):
        self.fixture()
        self.replace_first_main(lambda row: row["data"].update(ts=41))
        with self.assertRaisesRegex(verifier.EvidenceError, "event data differs"):
            verifier.verify(self.manifest_path, main=self.main)

    def test_redacted_original_is_fingerprint_only_with_protected_identity(self):
        self.fixture(redact_one_event=True)
        report = verifier.verify(self.manifest_path, main=self.main)
        self.assertEqual(report["verifiedOriginals"]["main"], {"full": 159, "fingerprintOnly": 1})
        self.replace_first_main(lambda row: row["data"].update(taskRef="elsewhere"))
        with self.assertRaisesRegex(verifier.EvidenceError, "Redacted journal identity"):
            verifier.verify(self.manifest_path, main=self.main)

    def test_originals_with_mismatched_event_hash_fail(self):
        self.fixture()
        self.main.write_bytes(self.main.read_bytes().replace(b'"ts":122', b'"ts":123', 1))
        with self.assertRaisesRegex(verifier.EvidenceError, "journal fingerprint"):
            verifier.verify(self.manifest_path, main=self.main)


if __name__ == "__main__":
    unittest.main()
