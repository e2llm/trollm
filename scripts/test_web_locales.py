"""Offline release checks for the two product language packs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import copy
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import web_locales as w


def response(batch, answers):
    text = json.dumps(answers, ensure_ascii=False)
    return {
        "model": batch["model"], "status": 200, "finish": "stop",
        "requestSha256": w.digest(batch), "text": text,
        "responseSha256": w.native.fingerprint(text), "at": "2026-12-28T10:30:00+00:00",
    }


class Review(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        p = self.pack = w.Pack("desktop", "fr")
        p.source = {str(i): "Open file " + str(i) for i in range(12)}
        p.proof = Path(folder.name, "receipt.json")
        p.target = Path(folder.name, "fr.json")
        p.values, p.receipts, p.rows = {}, {}, {}

    def draft(self):
        p = self.pack
        for key in p.source:
            p.draft(key, "Ouvrir le fichier " + key, p.model("draft", key, None))

    def approve(self):
        p = self.pack
        batch = p.batch("review", list(p.source))
        self.assertEqual(p.apply(batch, response(batch, dict.fromkeys(batch["messages"], True))), {})
        p.check()

    def test_all_manifests_agree(self):
        w.check_manifest()

    def test_per_action_guidance_invalidates_only_that_review(self):
        self.draft()
        self.approve()
        p = self.pack
        author = p.rows["3"][1]
        with patch.dict(w.NOTES["desktop"], {"3": "Read locally, without sending the file."}):
            self.assertEqual(p.select("draft"), ["3"])
            self.assertEqual(p.state("4"), "approved")
            p.draft("3", p.values["3"], author)
            batch = p.batch("review", ["3"])
            self.assertIn(w.NOTES["desktop"]["3"], next(iter(batch["messages"].values()))[1])
            self.assertNotEqual(batch["model"], author)
            with self.assertRaises(ValueError):
                p.check()

    def test_control_names_match_native_and_desktop(self):
        controls = w.product_controls()
        self.assertEqual(set(controls), w.entries().keys())
        self.assertEqual(controls, w.read(w.CONTROLS))
        self.assertIn(" ← ", controls["he"]["sendToPhone"])
        self.assertIn(" → ", controls["ja"]["androidImport"])
        self.assertEqual(controls["en"]["saveTrace"], "Save Perfetto trace…")
        self.assertEqual(controls["bn"]["history"], w.Pack("desktop", "bn").values["ui.history"])

    def test_json_order_cannot_move_messages_between_keys(self):
        p = self.pack
        batch = p.batch("draft", list(p.source))
        values = {label: "Ouvrir le fichier " + key
                  for label, key in zip(batch["messages"], batch["keys"], strict=True)}
        reordered = json.loads(w.compact(batch))
        self.assertNotEqual(list(reordered["messages"]), list(batch["messages"]))
        self.assertEqual(p.apply(reordered, response(batch, values)), {})
        self.assertEqual(p.values["10"], "Ouvrir le fichier 10")
        self.approve()
        self.assertEqual(w.read(p.target), p.values)
        self.assertEqual(len(w.read(p.proof)["receipts"]), 1)

    def test_stale_or_wrong_batch(self):
        p = self.pack
        batch = p.batch("draft", ["1"])
        reply = response(batch, dict.fromkeys(batch["messages"], "Ouvrir un fichier 1"))
        for field, value in [("finish", "length"), ("requestSha256", "0"*64), ("text", "{}"),
                             ("model", "another"), ("at", "2026-12-28")]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                p.apply(batch, {**reply, field: value})
        label = next(iter(batch["messages"]))
        with self.assertRaises(ValueError):
            p.apply(batch, response(batch, {label: "Ouvrir 1", "extra": "rien"}))
        with self.assertRaises(ValueError):
            p.apply(dict(batch, product="flow-review"), reply)
        p.source["1"] = "Read file 1"
        with self.assertRaises(ValueError):
            p.apply(batch, reply)
        self.assertFalse(p.target.exists())

    def test_independent_review_after_an_edit(self):
        p = self.pack
        self.draft()
        with self.assertRaises(ValueError):
            p.batch("review", ["2"], p.rows["2"][1])
        with self.assertRaises(ValueError):
            p.draft("2", p.values["2"])
        batch = p.batch("review", ["2"])
        p.apply(batch, response(batch, dict.fromkeys(batch["messages"], "Lire le fichier 2")))
        self.assertEqual(p.state("2"), "review")
        with self.assertRaises(ValueError):
            p.batch("review", ["2"], batch["model"])
        with self.assertRaises(ValueError):
            p.check()

    def test_receipt_scope_and_stale_evidence(self):
        self.draft()
        self.approve()
        for field, value in [("context", "unrelated"), ("source", {**self.pack.source, "4": "Read file 4"}),
                             ("values", {**self.pack.values, "4": "Ouvrez le fichier 4"}),
                             ("receipts", {}), ("rows", {})]:
            p = copy.deepcopy(self.pack)
            setattr(p, field, value)
            with self.subTest(field=field), self.assertRaises(ValueError):
                p.check()
        ref = self.pack.rows["4"][2]
        self.pack.receipts[ref]["model"] = self.pack.rows["4"][1]
        with self.assertRaises(ValueError):
            self.pack.check()

    def test_private_data_technical_tokens_direction_and_controls(self):
        src = "Open {name} in trollm via MCP with 4 MiB"
        for value in ["Ouvrir <a>{name} dans trollm via MCP avec 4 MiB",
                      "Ouvrir {name} dans TrollM via MCP avec 4 MiB",
                      "Ouvrir {name} dans trollm via MCP avec 4 MB",
                      "Ouvrir {name} dans trollm via MCP avec 5 MiB",
                      "Ouvrir {person} dans trollm via MCP avec 4 MiB",
                      "Ouvrir {name} {name} dans trollm via MCP avec 4 MiB",
                      "Ouvrir {name} dans trollm via MCP avec 4 MiB\u2066",
                      "Ouvrir {name} dans trollm via MCP avec 4 MiB\ud800",
                      "Ouvrir {name} dans trollm via MCP avec 4 MiB https://example.org"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                w.validate("fr", "sample", src, value)
        with self.assertRaises(ValueError):
            w.validate("he", "sample", src, src)
        w.validate("he", "sample", src, "פתיחה של {name} ב־trollm דרך MCP עם 4 MiB")
        w.validate("fr", "sample", src, "Ouvrir {name} dans trollm via MCP avec 4 MiB")


if __name__ == "__main__":
    unittest.main()
