import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

from jsonschema import Draft202012Validator
import make_selection_replay as replay


class SelectionReplayTests(unittest.TestCase):
    # Synthetic transfer records; these are not claimed browser captures.
    records = [{"id": "search", "tag": "input", "aria": {"label": "Search catalog"}},
               {"id": "submit", "tag": "button", "text": "Go"}]

    def files(self, **kwargs):
        data = replay.build_bundle(self.records, "Find the catalog search field", **kwargs)
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            return {member.name: archive.extractfile(member).read() for member in archive}

    def test_bundle_is_deterministic_pinned_and_read_only(self):
        for advice in [None, "The search input is appropriate.", "No password field is shown."]:
            with self.subTest(advice=advice):
                files = self.files(advice=advice)
                self.assertEqual(files, self.files(advice=advice))
                manifest = json.loads(files["manifest.json"])
                for entry in manifest["files"]:
                    self.assertEqual(entry["sha256"], hashlib.sha256(files[entry["path"]]).hexdigest())
                plan = json.loads(files[manifest["entryFlow"]])
                schema_path = Path(__file__).resolve().parents[2] / "schemas/execution-plan.v1.schema.json"
                Draft202012Validator(json.loads(schema_path.read_text())).validate(plan)
                self.assertNotIn("servers", plan["mcp"])
                registry = json.loads(files[manifest["taskRegistry"]])
                tools = {tool for task in registry["tasks"].values() for tool in task["tools"]}
                self.assertEqual(tools, {"local.filter_records", "local.prepare_worklist", "local.select_unique", "flow.choose"})
                select = registry["tasks"]["select"]
                self.assertEqual(select["toolArguments"]["local.select_unique"]["modelFields"], ["equals"])
                self.assertEqual(plan["nodes"]["select"]["routes"], {"no_selection": "declined"})
                self.assertEqual("reasoner" in plan["models"], advice is None)

    def test_record_text_and_advice_braces_are_data_not_template_instructions(self):
        records = [{"id": "sample", "text": "{{ secret }}"}]
        data = replay.build_bundle(records, "{{ question }}", advice="{{ advice }}")
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            prompts = b"".join(archive.extractfile(m).read() for m in archive if m.name.endswith(".md"))
        for data in [b"{{ secret }}", b"{{ question }}", b"{{ advice }}"]:
            self.assertNotIn(data, prompts)

    def test_synthetic_ticket_walkthrough_builds_from_three_separate_inputs(self):
        directory = Path(__file__).resolve().parents[2] / "flows/examples/selection-tickets"
        records_path = directory / "records.json"
        records = json.loads(records_path.read_text())
        ids = [r["id"] for r in records]
        self.assertTrue(all(isinstance(i, str) and i.strip() for i in ids))
        self.assertEqual(len(ids), len(set(ids)))
        opened = [r for r in records if r["status"] == "open"]
        printers = [r for r in opened if "printer" in r["subject"].lower()]
        self.assertEqual([r["id"] for r in printers if r["room"] == "Library"
                          and "jam" in r["subject"]], ["T-101"])
        self.assertFalse(any("scanner" in r["subject"].lower() for r in opened))
        self.assertEqual(len(printers), 2)
        with tempfile.TemporaryDirectory() as work:
            for case in ("library", "scanner", "printer"):
                with self.subTest(case=case):
                    question = directory / f"{case}-question.txt"
                    advice = directory / f"{case}-advice.txt"
                    text = {"question": question.read_text(), "advice": advice.read_text()}
                    for value in text.values():
                        self.assertTrue(value.strip())
                        for token in ids + ["no_selection", "declined", "selected"]:
                            self.assertNotIn(token, value)
                    output = Path(work) / f"{case}.tar"
                    subprocess.run(
                        [sys.executable, replay.__file__, "--records", records_path,
                         "--question", question, "--advice", advice, "--output", output],
                        check=True, capture_output=True,
                    )
                    data = output.read_bytes()
                    self.assertEqual(data, replay.build_bundle(records, **text))
                    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                        files = {m.name: archive.extractfile(m).read() for m in archive}
                    manifest = json.loads(files["manifest.json"])
                    self.assertEqual(manifest["format"], "trollm.flow-bundle.v1")
                    self.assertEqual(set(files), {"manifest.json", manifest["entryFlow"],
                        manifest["taskRegistry"], "prompts/context.md", "prompts/observe.md",
                        "prompts/select.md"})
                    tasks = json.loads(files[manifest["taskRegistry"]])["tasks"]
                    context = tasks["context"]["toolArguments"]["local.prepare_worklist"]
                    self.assertEqual(json.loads(context["fixed"]["input"])["items"], [text])
                    observe = tasks["observe"]["toolArguments"]["local.filter_records"]
                    self.assertEqual(observe["fixed"]["items"], records)
                    select = tasks["select"]["toolArguments"]["local.select_unique"]
                    self.assertEqual(select["fixed"], {"field": "/selected/id", "prefix": ""})
                    # Each candidate ID occurs only in its original record.
                    for identifier in ids:
                        self.assertEqual(sum(body.count(identifier.encode()) for body in files.values()), 1)

    def test_invalid_or_oversized_sources_are_refused_without_slicing(self):
        for records in [[], [{}], [{"id": 1}], [None], [{"id": "x", "text": "a" * (1024 * 1024)}]]:
            with self.assertRaises(ValueError):
                replay.build_bundle(records, "Find an entry")
        with self.assertRaises(ValueError):
            replay.build_bundle(self.records, "a" * 4097)

    def test_text_lookup_binds_original_fields_and_leaves_only_the_reference_model_owned(self):
        files = self.files(match_fields=["/aria/label", "/text"], advice="Use the search label.")
        registry = json.loads(files["selection-replay.tasks.yaml"])
        binding = registry["tasks"]["select"]["toolArguments"]["local.select_unique"]
        self.assertEqual(binding["modelFields"], ["equals"])
        self.assertEqual(binding["fixed"], {
            "field": ["/selected/aria/label", "/selected/text"],
            "matchMode": "string-contains", "prefix": ""})
        original = registry["tasks"]["observe"]["toolArguments"]["local.filter_records"]["fixed"]["items"]
        self.assertEqual(original, self.records)
        schema = json.loads((Path(__file__).resolve().parents[2] /
                            "schemas/local-select-unique.v1.input.schema.json").read_text())
        Draft202012Validator(schema).validate({**binding["fixed"], "items": [{"selected": r} for r in original], "equals": "Search catalog"})
        self.assertIn(b"literal text observed", files["prompts/select.md"])
        self.assertNotIn("stopBefore", binding["fixed"])

    def test_text_lookup_allows_original_records_without_synthetic_ids(self):
        replay.build_bundle([{"title": "An original ticket", "number": 123}],
                            "Find this ticket", match_fields=["/title"])
        for fields in ([], ["title"], ["/bad~2"], [7], ["/text"] * 33, "title"):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.files(match_fields=fields)
        with self.assertRaises(ValueError):
            self.files(stop_before=",")
        files = self.files(match_fields=["/text"], stop_before=",")
        registry = json.loads(files["selection-replay.tasks.yaml"])
        self.assertEqual(registry["tasks"]["select"]["toolArguments"]["local.select_unique"]["fixed"]["stopBefore"], ",")


if __name__ == "__main__":
    unittest.main()
