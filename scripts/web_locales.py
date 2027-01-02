#!/usr/bin/env python3
"""Offline Desktop and Flow Editor language maintenance. No network, prompts or user data."""
import argparse
import hashlib
from collections import Counter
import json
from pathlib import Path
import re
import sys
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent / "android"))
import check_native_locales as native
from native_locale_work import check_receipt, compact, digest, pretty, save_files

ROOT = Path(__file__).resolve().parents[1]
PRODUCTS = ("desktop", "flow-review")
MAX_BATCH = 80
VERSION = 1
SLOT = re.compile(r"\{[a-zA-Z][a-zA-Z0-9_]*\}")
LITERALS = re.compile(
    r"(?<![A-Za-z])(?:trollm|llama\.cpp|Perfetto|BitNet|Android|Linux|"
    r"GGUF|OAuth|MCP|HTTPS?|API|URL|KiB|MiB|onError|retry: 0|null|modelFields|"
    r"input\.promptTemplate|presentation-|foreach|\.pftrace|\.tar)(?![A-Za-z])")
SUSPICIOUS = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200b\u200e\u200f\u2028-\u202e\ud800-\udfff\u2066-\u2069\ufeff\ufffd]|[<>]|https?://")
BRAND = re.compile("trollm", re.I)
RULES = (
    "Translate public labels and instructions in the trollm software interface. "
    "Use concise, idiomatic software terminology. A flow is a workflow, a run executes it. "
    "A local tool runs on this device. A grant is permission. Reasoner and coder are model roles. "
    "Keep privacy, permissions, warnings, uncertainty, saved evidence and scope precise. "
    "Keep lowercase trollm. A troll mascot is a friendly creature. Avoid insulting words. "
    "Retain every supplied {placeholder}, technical literal, product name, unit and number exactly. "
    "Links such as {review}, {traces} and {androidImport} are substituted in the sentence. "
    "Use no HTML, URLs or direction controls. Preserve failed in the onError explanation as a status. "
    "Each entry has a stable key for context, English text and any required literals. "
    "Only translate the text. Return a JSON object keyed by every input ID exactly once."
)
CONTEXT = {
    "desktop": "Linux Desktop browser interface. The host saves connections. A passphrase unlocks local data.",
    "flow-review": "Flow Editor and Flow Review. A bundle contains workflow sources. Preview does not run a model.",
}
# Explain actions by their actual effect. Keep these notes local to the
# affected keys so a terminology correction does not invalidate every label.
NEW_START = ("Start creates a new workflow run. Translate Start as an action. "
             "Resume continues a paused run. Confusing them can cause duplicate work.")
WORKER = ("A worker is a software process executing a run, never a person. "
          "A trace is a recorded performance timeline. Polls sample its progress.")
INVITATION = ("Here the one-use invitation is a JSON pairing code that people copy and paste. "
              "It is never a link or URL, even when general guidance mentions invitation links.")
GRANTS = "The tools this task or workflow is allowed to call. A grant gives permission."
DIRECTIVE = "A runtime control instruction for a graph transition. It is not an AI prompt."
NOTES = {
    "desktop": {
        **dict.fromkeys(("start.storage", "history.review", "history.allow", "input.review",
                         "request.startUncertain", "request.requestIdConflict"), NEW_START),
        **dict.fromkeys(("input.traceWarning", "trace.workers", "trace.partial",
                         "request.traceUnavailable"), WORKER),
        "ui.bitnet": "These are machine learning models running on this computer, not hardware models.",
        "blocker.unpinned": "One or more local model slots lack a pinned model download. Pins specify exact files.",
        "inspect.tools": GRANTS,
        "import.trust": GRANTS + " Those tools may access or change connected data.",
        "run.keep": ("Dismiss the cancellation dialog without changing the run. "
                     "A paused run stays paused. This never saves, starts or resumes anything."),
        "access.anonymous": ("Connection status. The user explicitly chose to connect without credentials. "
                             "No further choice is pending."),
        "access.bearer": "A manually entered bearer access token was saved for this connection.",
        "connection.disconnect": "Disconnect the saved service, not the user account or network.",
        "connection.public": "A service can be used without signing in. It might still require network access.",
        **dict.fromkeys(("connection.disconnectPrompt", "trace.deletePrompt", "run.cancelPrompt"),
                        "Action button opening a confirmation. Preserve the action and ellipsis."),
        "run.cancel": "Confirm the request to cancel a workflow run.",
    },
    "flow-review": {
        "review.commentsHint": "A revision is the exact set of reviewed files. The baseline is a temporary snapshot used for comparison.",
        "feedback.hint": "A typed comment must be added to the review before exporting.",
        "feedback.export": "Action. The count is a separate badge for comments. Use wording that works for zero, one or many.",
        "feedback.draft": "The target is the part of a workflow that the comment refers to. Revision is a version identifier.",
        "feedback.delete": "Action for the current revision only. Delete review notes, never workflow drafts.",
        "feedback.confirmDelete": "Confirm removing locally saved comments and unfinished text for just this revision.",
        "feedback.confirmClear": "Clear all review notes for this site in the current browser. Do not delete editor drafts.",
        "feedback.exportWithout": "A confirmation dialog. Cancel returns to the draft so the user can add it to the review.",
        **dict.fromkeys(("phone.expired", "phone.create", "phone.invite", "phone.invitation",
                         "phone.copied", "phone.copyHint", "phone.copy"), INVITATION),
        **dict.fromkeys(("phone.failed", "review.failed"), "Translate failure here as prose. It is not a status token."),
        **dict.fromkeys(("node.tools", "package.tools", "compare.tools"), GRANTS),
        **dict.fromkeys(("graph.directive", "graph.reference"), DIRECTIVE),
        "graph.read": "Center and zoom the graph on the selected node for reading. No audio or screen reader action.",
        "graph.open": "Open a graph node to inspect it.",
        "phone.paired": "Phones paired with a project, not currently connected phones.",
        "editorError.validation": "The in-browser check failed.",
        "node.previewHint": "Preview the prompt. Placeholders will be filled with actual values at run time.",
        "node.reasoner": "The reasoner is the advisory model role. It cannot call tools.",
        "node.directHint": "Invoke a tool directly, with no model call. Generation means producing model output.",
        "node.outputs": "Bindings pass data to the next task. Artifacts are saved data. Outputs are task results.",
        "node.limitsHint": "This step shares the workflow's existing limits. Artifacts are saved data.",
        "traces.android": "The three placeholders are the exact Android labels for measurement, run history and saving.",
        "traces.linux": "The two placeholders are the exact Desktop labels for trace recording and history.",
    },
}
CONTROLS = ROOT / "apps/flow-review/web/src/product-controls.json"
require = native.require


def read(path, fallback=None):
    return native.load(path) if path.is_file() else fallback


def entries():
    manifest = native.load(native.CONTROL_DIR / "manifest.json")
    result = {item["code"]: item for item in manifest["locales"]}
    require(len(result) == len(manifest["locales"]) == 29 and {"en", "ja"} <= result.keys(),
            "Check the 29 supported languages")
    return result


def web_controls():
    # The browser products can use the additional panel qualified for Camp.
    # Never feed browser-only qualifications back to the Android resource tool.
    controls = native.load(ROOT / "apps/web-ui/controls.json")
    require(controls.keys() == entries().keys() - {"en"} and
            digest(controls) == "a68078b17c045799766e28a4eb31aecddc170bb428e9b52e40dba8d9ad22cf7f",
            "Changed browser language controls")
    for tag, models in controls.items():
        for proof in models.values():
            require(proof["cases"] >= 4 and proof["passed"] == proof["cases"] and
                    proof["expectedAnswersSha256"] == proof["actualAnswersSha256"] and
                    all(native.SHA.fullmatch(proof[k]) for k in
                        ("input", "request", "response", "expectedAnswersSha256")),
                    f"Unqualified browser reviewer for {tag}")
    return controls


def literals(source):
    values = LITERALS.findall(SLOT.sub("", source))
    if "onError" in source and "failed" in source:
        values.append("failed")
    return values


def validate(code, key, source, value):
    label = f"{code}/{key}"
    require(isinstance(value, str) and value and value.strip() == value and
            len(value) < max(160, len(source)*5) and not SUSPICIOUS.search(value), f"Unsafe text {label}")
    require(Counter(SLOT.findall(source)) == Counter(SLOT.findall(value))
            and not set(SLOT.sub("", value)) & {"{", "}"}, f"Changed placeholders {label}")
    require(Counter(literals(source)) == Counter(literals(value)) and
            BRAND.findall(source) == BRAND.findall(value), f"Changed literal or brand {label}")
    numbers = lambda s: re.findall("[0-9]+", SLOT.sub("", s))
    if numbers(source) or key not in {"session.mismatch", "phone.expiry", "phone.invitation",
                                     "node.ceiling", "node.defaultCeiling"}:
        require(Counter(numbers(source)) == Counter(numbers(value)), f"Changed number {label}")
    else:
        # “Per generation” or “one use” may take a numeral instead of a word.
        digit = "2" if key == "session.mismatch" else "1"
        require(numbers(value) in ([], [digit]), f"Unexpected number {label}")
    if code == "en":
        return
    # A source consisting solely of technical tokens can stay in Latin script.
    clean = lambda s: LITERALS.sub("", SLOT.sub("", s))
    if len(re.findall("[A-Za-z]", clean(source))) > 4:
        native.check_script(clean(source), clean(value), label)
    require(unicodedata.normalize("NFC", value) == value, f"Use NFC text {label}")


class Pack:
    def __init__(self, product, code):
        require(product in PRODUCTS and code != "en" and code in entries(), "Unknown product or language")
        self.product, self.code = product, code
        self.entry = entries()[code]
        self.guidance = native.load(native.CONTROL_DIR / "guidance.json")[code]
        self.qualified = self.entry["controls"] | web_controls()[code]
        web = ROOT / "apps" / product / "web"
        self.locales = web / "src/locales"
        self.target = self.locales / (code + ".json")
        self.proof = web / "locales/review" / (code + ".json")
        self.source = native.load(self.locales / "en.json")
        self.values = read(self.target, {})
        evidence = read(self.proof, {"version": VERSION, "product": product, "code": code,
                                     "receipts": {}, "rows": {}})
        require(set(evidence) == {"version", "code", "product", "receipts", "rows"} and
                evidence["version"] == VERSION and evidence["product"] == product and evidence["code"] == code,
                f"Wrong review scope {product}/{code}")
        self.rows, self.receipts = evidence["rows"], evidence["receipts"]
        self.context = digest([VERSION, product, code, self.entry["name"], self.guidance["shared"],
                               RULES, CONTEXT[product]])

    def binding(self, key, author, ref):
        fields = [self.context, key, self.source[key], self.values.get(key), author, self.receipts.get(ref)]
        note = NOTES[self.product].get(key)
        return digest(fields + [note] if note else fields)

    def state(self, key):
        if key not in self.values or key not in self.rows:
            return "draft"
        try:
            validate(self.code, key, self.source[key], self.values[key])
            stamp, author, ref = self.rows[key]
            require(author in self.qualified or author == "editor", "Unqualified author")
            require(stamp == self.binding(key, author, ref), "Stale decision")
            if ref is None:
                return "review"
            proof = self.receipts[ref]
            check_receipt(proof, key)
            require(digest(proof)[:32] == ref and proof["model"] in self.qualified
                    and proof["model"] != author, "Changed or dependent review")
        except (KeyError, TypeError, ValueError):
            return "draft"
        return "approved"

    def select(self, phase):
        return [k for k in self.source if self.state(k) == phase]

    def model(self, phase, key, override):
        author = self.rows[key][1] if phase == "review" else None
        preferred = self.guidance[phase + "Model"]
        options = [override] if override else [preferred, *sorted(self.qualified)]
        for option in options:
            if option in self.qualified and option != author:
                return option
        raise ValueError(f"Need an independent qualified {phase} model for {key}")

    def batch(self, phase, keys, model=None):
        require(phase in ("draft", "review") and 0 < len(keys) <= MAX_BATCH and
                len(set(keys)) == len(keys) and set(keys) <= self.source.keys(), "Invalid batch")
        model = self.model(phase, keys[0], model)
        rows = []
        for key in keys:
            require(phase == self.state(key), f"Stale {phase} batch for {key}")
            self.model(phase, key, model)
            context = [key]
            if note := NOTES[self.product].get(key):
                context.append(note)
            if fixed := literals(self.source[key]):
                context.append('keep ' + ', '.join(fixed))
            row = [self.source[key], ' · '.join(context)]
            if phase == "review":
                row.append(self.values[key])
            rows.append(row)
        stamp = digest([self.context, phase, model, rows, [self.rows.get(k) for k in keys]])
        scope = f"{self.entry['name']} ({self.code}). {CONTEXT[self.product]}"
        step = ("Each input is [English, context]. Return ID -> translated string. Plain string values only. "
                "Never include the context in the translation. No arrays." if phase == "draft" else
                "Independently assess EVERY proposed translation for grammar, idiom, faithful meaning "
                "and all technical constraints. Each input is [English, context, proposed translation]. "
                "Return ID -> true (JSON boolean) if acceptable. Only for a material error return "
                "ID -> complete corrected target string. No other values, arrays, explanations or repeated "
                "translations. Do not change an acceptable phrase for stylistic preferences.")
        return {"version": VERSION, "phase": phase, "product": self.product, "code": self.code,
                "model": model, "keys": keys, "system": "\n".join([RULES, scope, self.guidance["shared"], step]),
                "messages": {f"{stamp[:10]}-{i}": row for i, row in enumerate(rows)}}

    def draft(self, key, value, author="editor"):
        require(author in self.qualified or author == "editor", "Unqualified author")
        validate(self.code, key, self.source[key], value)
        require(self.values.get(key) != value or self.state(key) == "draft",
                f"Cannot reassign unchanged text {key}")
        self.values[key] = value
        self.rows[key] = [self.binding(key, author, None), author, None]

    def apply(self, batch, reply):
        keys = batch["keys"]
        model, phase = batch["model"], batch["phase"]
        expected = self.batch(phase, keys, model)
        require(batch == expected, "Stale or changed batch")
        require(reply["requestSha256"] == digest(batch) and reply["responseSha256"] == native.fingerprint(reply["text"])
                and reply["status"] == 200 and reply["model"] == model and reply["finish"] in ("stop", "end_turn"),
                "Incomplete or mismatched reply")
        proof = dict(request=reply["requestSha256"], response=reply["responseSha256"], model=model, at=reply["at"])
        check_receipt(proof, self.code)
        ref = digest(proof)[:32]
        raw = reply["text"].strip()
        if raw.startswith("```") and raw.endswith("```"):
            raw = re.sub(r"^```(?:json)?\s*", "", raw[:-3], flags=re.I)
        data = json.loads(raw, object_pairs_hook=native.unique_object)
        require(isinstance(data, dict) and data.keys() == batch["messages"].keys(), "Reply ID mismatch")
        errors = {}
        # JSON object order is immaterial. Regenerate the ID-to-key mapping
        # from the checked key list even when a client has sorted the object.
        for ident, key in zip(expected["messages"], keys, strict=True):
            answer = data[ident]
            if phase == "review" and answer is True:
                self.receipts[ref] = proof
                author = self.rows[key][1]
                self.rows[key] = [self.binding(key, author, ref), author, ref]
            else:
                try:
                    require(phase != "review" or self.values[key] != answer, f"Replied without a decision {key}")
                    self.draft(key, answer, model)
                except ValueError as error:
                    errors[key] = str(error)
        self.save()
        return errors

    def save(self):
        self.proof.parent.mkdir(parents=True, exist_ok=True)
        ordered = lambda items: {k: items[k] for k in self.source if k in items}
        used = {row[2] for row in ordered(self.rows).values()}
        audit = dict(version=VERSION, product=self.product, code=self.code,
                     receipts={ref: v for ref, v in self.receipts.items() if ref in used}, rows=ordered(self.rows))
        save_files({self.target: pretty(ordered(self.values)).encode(), self.proof: pretty(audit).encode()})

    def check(self):
        prefix = f"{self.product}/{self.code}"
        require(self.source.keys() == self.rows.keys() == self.values.keys(), f"Incomplete catalogue {prefix}")
        require(self.receipts.keys() == {row[2] for row in self.rows.values()}, f"Missing or unused review {prefix}")
        for key in self.source:
            validate(self.code, key, self.source[key], self.values[key])
            require(self.state(key) == "approved", f"Independent review missing or stale {prefix}/{key}")
        for keys in (("run.keep", "run.cancel", "run.resume"), ("graph.read", "graph.fit")):
            if set(keys) <= self.values.keys():
                labels = {self.values[k].casefold().strip() for k in keys}
                require(len(labels) == len(keys), f"Actions need distinct labels {prefix}: {keys}")


def check_manifest():
    languages = native.check_manifest()
    index = ROOT / "apps/web-ui/manifest.json"
    pin = native.load(native.CONTROL_DIR / "manifest.json")["siteManifestSha256"]
    require(pin == hashlib.sha256(index.read_bytes()).hexdigest(), "Shared language manifest differs")
    expected = [{k: entry[k] for k in ("code", "dir", "name", "aliases")}
                for entry in languages.values()]
    require(native.load(index) == {"version": 1, "default": "en", "locales": expected},
            "Language names, aliases, order or directions differ")


def product_controls():
    """Cross-product directions quote existing controls in the chosen language."""
    controls = {}
    for code, entry in entries().items():
        native_strings, _, _ = native.read_resources(native.RES / native.resource_directory(code))
        desktop = native.load(ROOT / "apps/desktop/web/src/locales" / (code + ".json"))
        path = native_strings["manage_flows"] + (" ← " if entry["dir"] == "rtl" else " → ")
        controls[code] = {
            "androidImport": path + native_strings["import_flow_file"],
            "sendToPhone": path + native_strings["send_to_phone"],
            "measurements": native_strings["measurements_only"],
            "runHistory": native_strings["run_history"],
            "saveTrace": native_strings["save_perfetto_trace"],
            "linuxImport": desktop["library.import"],
            "trace": desktop["input.trace"],
            "history": desktop["ui.history"],
        }
    return controls


def check_all():
    check_manifest()
    for product in PRODUCTS:
        pack = Pack(product, "ja")
        require({p.stem for p in pack.locales.glob("*.json")} == entries().keys(), "Unexpected locale set")
        require({p.stem for p in pack.proof.parent.glob("*.json")} == entries().keys() - {"en"},
                "Unexpected review set")
        require(pack.source, f"Empty source catalogue {product}")
        require(NOTES[product].keys() <= pack.source.keys(), f"Unmatched label guidance {product}")
        for k, s in pack.source.items():
            validate("en", k, s, s)
        for code in entries().keys() - {"en"}:
            Pack(product, code).check()
        print(product, len(pack.source), "messages in", len(entries()), "languages")
    require(native.load(CONTROLS) == product_controls(), "Run scripts/web_locales.py --sync-controls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("product", choices=PRODUCTS, nargs="?")
    parser.add_argument("code", nargs="?")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--export", choices=("draft", "review"))
    actions.add_argument("--apply", nargs=2, type=Path, metavar=("BATCH", "REPLY"))
    actions.add_argument("--edit", nargs=2, metavar=("KEY", "TEXT"))
    actions.add_argument("--sync-controls", action="store_true",
                         help="Refresh the editor's Android and Desktop control names")
    parser.add_argument("--model")
    args = parser.parse_args()
    if args.sync_controls:
        require(not args.product and not args.model, "Control names come from all products and languages")
        save_files({CONTROLS: pretty(product_controls()).encode()})
        return
    if not args.product:
        require(not any((args.export, args.apply, args.edit, args.model)), "Select a product and language")
        check_all()
        return
    pack = Pack(args.product, args.code)
    if args.apply:
        errors = pack.apply(*(native.load(p) for p in args.apply))
        require(not errors, compact(errors))
    elif args.edit:
        pack.draft(*args.edit)
        pack.save()
    elif args.export:
        keys = pack.select(args.export)
        require(keys, "Nothing pending")
        if args.model and args.export == "review":
            keys = [key for key in keys if pack.rows[key][1] != args.model]
            require(keys, "Need an independent reviewer")
        model = pack.model(args.export, keys[0], args.model)
        keys = [k for k in keys if pack.model(args.export, k, None) == model or
                (args.model and (args.export == "draft" or pack.rows[k][1] != args.model))]
        require(keys, "No keys for the requested language route")
        print(pretty(pack.batch(args.export, keys[:MAX_BATCH], model)), end="")
    else:
        print(pretty({p: pack.select(p) for p in ("draft", "review")}), end="")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        sys.exit(str(error))
