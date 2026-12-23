"""Offline tests with synthetic public messages and model receipts."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import check_native_locales as native
import native_locale_work as work


LOCALES = "ar bn de en es es-419 fa-IR fil-PH fr he hi-IN id-ID ja ko mr-IN ms-MY pt pt-BR ru sw ta-IN te-IN th-TH tr-TR uk ur-PK uz-Latn-UZ vi-VN zh-Hans".split()
MODELS = ("synthetic-drafter", "synthetic-reviewer", "synthetic-third")
PROOF = dict(cases=4, passed=4, input="a" * 64, request="b" * 64, response="c" * 64,
             expectedAnswersSha256="d" * 64, actualAnswersSha256="d" * 64)
ENGLISH = {
    "welcome": 'Open trollm for %1$s.\nInspect "%2$s" in C:\\test.',
    "run_history": "Run history",
    "benchmark_safety_reserve": "Recharge above 20% before starting.",
    "mascot": "A tiny troll looks after a task.",
}
ARABIC = {
    "welcome": 'افتح trollm من أجل %1$s.\nافحص "%2$s" في C:\\test.',
    "run_history": "سجل التشغيل",
    "benchmark_safety_reserve": "اشحن البطارية فوق ٢٠٪ قبل البدء.",
    "mascot": "شخصية صغيرة ودودة تعتني بمهمة.",
    "count_zero": "%1$d تشغيل",
    "count_one": "%1$d تشغيل",
    "count_two": "%1$d تشغيلان",
    "count_few": "%1$d تشغيلات",
    "count_many": "%1$d تشغيلًا",
    "count_other": "%1$d تشغيل",
}


class NativeLocaleWorkTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.android = Path(self.temp.name) / "apps/android"
        self.res = self.android / "app/src/main/res"
        self.control = self.android / "locales"
        patcher = patch.multiple(native, ANDROID=self.android, RES=self.res, CONTROL_DIR=self.control)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.control.mkdir(parents=True)
        self.english = dict(ENGLISH)
        self.context = {key: f"Synthetic native context for {key}" for key in self.english}
        self.context.update({f"count_{cat}": f"Synthetic workflow count, {cat} quantity"
                             for cat in work.QUANTITIES})
        self.entries = {code: dict(code=code, name=code, aliases=[],
                                   dir="rtl" if code in {"ar", "fa-IR", "he", "ur-PK"} else "ltr",
                                   pluralCategories=list(work.QUANTITIES if code == "ar" else ("one", "other")))
                        for code in LOCALES}
        for code, entry in self.entries.items():
            if code != "en":
                entry["controls"] = {model: dict(PROOF) for model in MODELS}
        self.guide = {code: dict(shared="Synthetic regional guidance", native="Synthetic native guidance",
                                 draftModel=MODELS[0], reviewModel=MODELS[1]) for code in LOCALES if code != "en"}
        self.write_manifest()
        self.write_json(self.control / "guidance.json", self.guide)
        self.write_english()
        self.write_json(self.control / "context.json", self.context)
        config = ET.Element("locale-config")
        for code in LOCALES:
            ET.SubElement(config, "locale", {native.ANDROID_NS + "name": code})
        self.write_bytes(self.res / "xml/locales_config.xml", work.xml_bytes(config))
        picker = self.android / "app/src/main/java/com/trollm/app/ui/LanguagePicker.kt"
        self.write_bytes(picker, "\n".join(f'AppLanguage("{code}", "{code}")' for code in LOCALES).encode())
        manifest = ET.Element("manifest")
        ET.SubElement(manifest, "application", {native.ANDROID_NS + "supportsRtl": "true",
                                                native.ANDROID_NS + "localeConfig": "@xml/locales_config"})
        self.write_bytes(self.android / "app/src/main/AndroidManifest.xml", work.xml_bytes(manifest))
        self.write_bytes(self.android / "app/build.gradle.kts", b"language { enableSplit = false }")

    def write_bytes(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)

    def write_json(self, path, value):
        self.write_bytes(path, work.pretty(value).encode("utf-8"))

    def write_manifest(self):
        self.write_json(self.control / "manifest.json", dict(version=1, default="en", siteManifestSha256="e" * 64,
                                                             locales=list(self.entries.values())))

    def write_english(self):
        strings = ET.Element("resources")
        for key, value in self.english.items():
            node = ET.SubElement(strings, "string", name=key)
            if key == "benchmark_safety_reserve":
                node.set("formatted", "false")
            node.text = work.quote_android(value)
        self.write_bytes(self.res / "values/strings.xml", work.xml_bytes(strings))
        plurals = ET.Element("resources")
        count = ET.SubElement(plurals, "plurals", name="count")
        ET.SubElement(count, "item", quantity="one").text = work.quote_android("%1$d run")
        ET.SubElement(count, "item", quantity="other").text = work.quote_android("%1$d runs")
        self.write_bytes(self.res / "values/plurals.xml", work.xml_bytes(plurals))

    def cli(self, *args, error=None):
        output, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(stderr):
            if error:
                with self.assertRaises(SystemExit) as raised:
                    work.main([str(arg) for arg in args])
                self.assertEqual(1, raised.exception.code)
                self.assertIn(error, stderr.getvalue())
            else:
                work.main([str(arg) for arg in args])
                self.assertEqual("", stderr.getvalue())
        return output.getvalue()

    def pack(self, code="ar"):
        return work.Pack(code, native.check_manifest())

    def export(self, phase, directory, *options, code="ar"):
        path = self.android / directory
        self.cli("export", phase, code, path, *options)
        return list(sorted(path.glob("*.json")))

    def reply(self, batch_path, values):
        batch = native.load(batch_path)
        messages = batch["request"]["messages"]
        text = work.compact({ident: values[msg["resource"]] for ident, msg in messages.items()})
        return dict(model=batch["model"], at="2026-12-21T12:00:00+00:00", requestSha256=batch["requestSha256"],
                    responseSha256=native.fingerprint(text), status=200, finish="stop", text=text)

    def apply(self, batch_path, reply, error=None):
        reply_path = self.android / "reply.json"
        self.write_json(reply_path, reply)
        self.cli("apply", batch_path, reply_path, error=error)

    def draft_all(self):
        batches = self.export("draft", "draft", "--limit", "6")
        self.assertGreater(len(batches), 1)
        # An unrelated earlier batch may apply without staling a later one.
        for batch_path in batches:
            request = json.loads(self.cli("request", batch_path))
            self.assertEqual(native.load(batch_path)["requestSha256"], work.digest(request))
            self.apply(batch_path, self.reply(batch_path, ARABIC))
        self.assertEqual(set(ARABIC), set(self.pack().status()["pending"]))

    def approve_all(self):
        self.draft_all()
        for batch in self.export("review", "review"):
            self.apply(batch, self.reply(batch, dict.fromkeys(ARABIC, True)))
        self.assertEqual(len(ARABIC), self.pack().status()["approved"])

    def test_draft_review_roundtrip_and_correction_requires_independent_reviewer(self):
        self.assertEqual(set(ARABIC), set(json.loads(self.cli("status", "ar"))[0]["missing"]))
        self.draft_all()
        with self.assertRaisesRegex(ValueError, "Missing reviewer receipt"):
            native.check_all(locales=["ar"])
        self.cli("export", "review", "ar", self.android / "bad-model", "--key", "welcome",
                 "--model", MODELS[0], error="No qualified independent review model")
        batches = self.export("review", "review")
        self.assertEqual(1, len(batches))
        batch_path = batches[0]
        batch = native.load(batch_path)
        self.assertEqual(MODELS[1], batch["model"])
        candidate = next(message for message in batch["request"]["messages"].values()
                         if message["resource"] == "welcome")
        self.assertEqual(ARABIC["welcome"], candidate["candidate"])
        self.assertEqual(ENGLISH["welcome"], candidate["source"])
        decisions = dict.fromkeys(ARABIC, True)
        decisions["run_history"] = "تاريخ التشغيل"
        self.apply(batch_path, self.reply(batch_path, decisions))
        pack = self.pack()
        self.assertEqual(MODELS[1], pack.rows["run_history"][1])
        self.assertIsNone(pack.rows["run_history"][2])
        self.assertEqual(["run_history"], pack.status()["pending"])
        self.assertEqual(len(ARABIC) - 1, pack.status()["approved"])
        correction = self.export("review", "corrected")[0]
        self.assertNotEqual(MODELS[1], native.load(correction)["model"])
        self.apply(correction, self.reply(correction, {"run_history": True}))
        self.assertEqual(len(ARABIC), native.check_all(locales=["ar"])["ar"])
        self.assertEqual([*work.QUANTITIES], list(native.read_resources(pack.directory)[1]["count"]))
        self.assertEqual(ARABIC["welcome"], self.pack().target["welcome"].value)
        self.assertEqual([], self.export("draft", "nothing-draft"))
        self.assertEqual([], self.export("review", "nothing-review"))

    def test_incremental_addition_and_conflicting_reviews_preserve_unchanged_approvals(self):
        self.approve_all()
        original_rows = deepcopy(self.pack().rows)
        self.english["new_title"] = "Current run"
        self.write_english()
        self.cli("status", "ar", error='"missing":["new_title"]')
        self.context["new_title"] = "Synthetic heading for the selected execution"
        self.write_json(self.control / "context.json", self.context)
        batch_path = self.export("draft", "addition")[0]
        self.assertEqual(["new_title"], native.load(batch_path)["keys"])
        reply = self.reply(batch_path, {"new_title": "التشغيل الحالي"})
        fenced = "```json\n" + reply["text"] + "\n```"
        self.apply(batch_path, {**reply, "text": fenced, "responseSha256": native.fingerprint(fenced)})
        pack = self.pack()
        self.assertEqual(original_rows, {key: pack.rows[key] for key in original_rows})
        self.assertEqual(["new_title"], pack.status()["pending"])
        first = self.export("review", "addition-review")[0]
        alternate = self.export("review", "alternate-review", "--model", MODELS[2])[0]
        self.apply(first, self.reply(first, {"new_title": True}))
        self.apply(alternate, self.reply(alternate, {"new_title": True}), error="Stale or changed batch")
        self.assertEqual(len(ARABIC) + 1, native.check_all(locales=["ar"])["ar"])
        self.assertEqual(original_rows, {key: self.pack().rows[key] for key in original_rows})

    def test_reject_stale_batch_after_source_context_and_target_edits(self):
        self.approve_all()
        source_batch = self.export("draft", "source-change", "--key", "welcome")[0]
        self.english["welcome"] += " Open now."
        self.write_english()
        self.apply(source_batch, self.reply(source_batch, ARABIC), error="Stale or changed batch")
        context_batch = self.export("draft", "context-change", "--key", "run_history")[0]
        self.context["run_history"] += " New screen context."
        self.write_json(self.control / "context.json", self.context)
        self.apply(context_batch, self.reply(context_batch, ARABIC), error="Stale or changed batch")
        target_batch = self.export("review", "target-change", "--key", "mascot")[0]
        path = self.pack().directory / "strings.xml"
        path.write_text(path.read_text().replace(ARABIC["mascot"], "شخصية صغيرة تعتني بالمهمة."), encoding="utf-8")
        self.apply(target_batch, self.reply(target_batch, {"mascot": True}), error="Redraft before reviewing")
        self.assertEqual({"welcome", "run_history", "mascot"}, set(self.pack().status()["stale"]))
        self.assertEqual({"welcome", "run_history", "mascot"}, set(self.pack().selected_keys("draft")))

    def test_reject_stale_or_changed_batch_after_guidance_panel_or_previous_reply(self):
        first = self.export("draft", "panel", "--key", "run_history")[0]
        self.guide["ar"]["native"] += " Additional terminology."
        self.write_json(self.control / "guidance.json", self.guide)
        self.apply(first, self.reply(first, ARABIC), error="Stale or changed batch")
        panel_batch = self.export("draft", "panel2", "--key", "run_history")[0]
        self.entries["ar"]["controls"][MODELS[0]]["request"] = "f" * 64
        self.write_manifest()
        self.apply(panel_batch, self.reply(panel_batch, ARABIC), error="Stale or changed batch")
        active = self.export("draft", "active", "--key", "run_history")[0]
        changed = self.android / "changed-batch.json"
        data = native.load(active)
        data["request"]["instructions"] += " Edited instructions."
        self.write_json(changed, data)
        self.cli("request", changed, error="Stale or changed batch")
        reply = self.reply(active, ARABIC)
        self.apply(active, reply)
        self.apply(active, reply, error="Stale or changed batch")
        self.assertEqual(["run_history"], self.pack().status()["pending"])

    def test_response_key_placeholder_brand_direction_and_fingerprint_failures_leave_no_partial_pack(self):
        batch_path = self.export("draft", "negative", "--key", "run_history", "--key", "welcome")[0]
        valid = self.reply(batch_path, ARABIC)
        decisions = json.loads(valid["text"])
        ids = {msg["resource"]: ident for ident, msg in native.load(batch_path)["request"]["messages"].items()}
        missing = dict(decisions)
        missing.pop(ids["welcome"])
        for suffix, bad_text, error in (
                ("missing", work.compact(missing), "Response key set differs"),
                ("extra", work.compact({**decisions, "extra": "text"}), "Response key set differs"),
                ("duplicate", valid["text"][:-1] + f',"{ids["welcome"]}":"duplicate"' + "}", "Duplicate JSON key"),
                ("placeholder", work.compact({**decisions, ids["welcome"]: ARABIC["welcome"].replace("%2$s", "%2$d")}),
                 "Changed format placeholders"),
                ("brand", work.compact({**decisions, ids["welcome"]: ARABIC["welcome"].replace("trollm", "Trollm")}),
                 "Changed lowercase trollm"),
                ("bidi", work.compact({**decisions, ids["welcome"]: ARABIC["welcome"] + "\u202e"}), "Directional controls"),
                ("bidi-mark", work.compact({**decisions, ids["welcome"]: "\u200f" + ARABIC["welcome"]}), "Directional controls"),
                ("boolean", work.compact({**decisions, ids["welcome"]: True}), "Expected translation text")):
            with self.subTest(suffix=suffix):
                self.apply(batch_path, {**valid, "text": bad_text, "responseSha256": native.fingerprint(bad_text)},
                           error=error)
                self.assertFalse(self.pack().directory.exists())
                self.assertFalse(self.pack().review_path.exists())
        for field, value, error in (("model", MODELS[2], "Wrong model"),
                                    ("requestSha256", "0" * 64, "Wrong model"),
                                    ("responseSha256", "0" * 64, "Wrong model"),
                                    ("finish", "length", "Incomplete provider response"),
                                    ("at", "2026-12-21T12:00:00", "Receipt time")):
            with self.subTest(field=field):
                self.apply(batch_path, {**valid, field: value}, error=error)
        self.apply(batch_path, valid)
        self.assertEqual({"welcome", "run_history"}, set(self.pack().status()["pending"]))

    def test_prune_removes_obsolete_resources_and_receipts(self):
        self.approve_all()
        self.english.pop("mascot")
        self.context.pop("mascot")
        self.write_english()
        self.write_json(self.control / "context.json", self.context)
        self.assertEqual(["mascot"], self.pack().status()["obsolete"])
        self.cli("prune", "ar")
        self.assertNotIn("mascot", self.pack().rows)
        self.assertNotIn("mascot", self.pack().target)
        self.assertEqual(len(ARABIC) - 1, native.check_all(locales=["ar"])["ar"])

    def test_new_plural_requires_other_and_legacy_qualifiers_remain_canonical(self):
        self.cli("export", "draft", "ar", self.android / "incomplete-plural", "--key", "count_one",
                 error="Include count_other")
        self.cli("export", "draft", "ar", self.android / "too-small", "--limit", "1",
                 error="Increase batch limit")
        for code, directory, text in (("he", "values-iw", "היסטוריית הרצות"),
                                      ("id-ID", "values-in-rID", "Riwayat eksekusi")):
            batch = self.export("draft", code, "--key", "run_history", code=code)[0]
            self.assertEqual(code, native.load(batch)["locale"])
            self.apply(batch, self.reply(batch, {"run_history": text}))
            pack = self.pack(code)
            self.assertEqual(directory, pack.directory.name)
            self.assertTrue((pack.directory / "strings.xml").is_file())
            self.assertEqual(code, native.load(pack.review_path)["locale"])

    def test_no_longer_qualified_author_and_reviewer_are_detected(self):
        self.approve_all()
        # A reviewer no longer passing the language panel requires a fresh
        # independent review, while a removed author requires redrafting.
        reviewer_removed = deepcopy(self.entries)
        reviewer_removed["ar"]["controls"].pop(MODELS[1])
        self.entries = reviewer_removed
        self.write_manifest()
        pack = self.pack()
        self.assertEqual(set(ARABIC), set(pack.selected_keys("review")))
        self.assertEqual([], pack.selected_keys("draft"))
        self.entries["ar"]["controls"][MODELS[1]] = dict(PROOF)
        self.entries["ar"]["controls"].pop(MODELS[0])
        self.write_manifest()
        pack = self.pack()
        self.assertEqual(set(ARABIC), set(pack.selected_keys("draft")))
        self.assertEqual([], pack.selected_keys("review"))


if __name__ == "__main__":
    unittest.main()
