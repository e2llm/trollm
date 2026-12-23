#!/usr/bin/env python3
"""Prepare offline Android translation and independent review batches."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import xml.etree.ElementTree as ET

import check_native_locales as native


VERSION = 1
MAX_ROWS = 96
DEFAULT_LIMIT = 40
QUANTITIES = ("zero", "one", "two", "few", "many", "other")
RECEIPT_FIELDS = {"request", "response", "at", "model"}

INSTRUCTIONS = """Translate public trollm Android interface messages for the indicated locale.
Preserve the exact lowercase Latin brand trollm, support identifiers camp.trollm.im and insitu,
and authored starter titles Summarize text and Check a total. A standalone troll refers to a
fictional character when used as a mascot. Use the context and regional guidance; describe the
character by appearance if a literal translation would be insulting or imply online harassment.
Keep positional format placeholders, repeated arguments, %% escapes, line breaks, units,
technical thresholds, model names and actual identifiers. Keep SHA-256, GGUF, JSON, JSONL,
OAuth, E2LLM, MLflow, EvalHub, Perfetto, BitNet, QAIRT, HTP, MCP, HTTPS, HTTP, ZIP,
MiB, KiB, nWh and µAh where supplied. Do not insert directional controls.
Local and offline describe different properties. Preserve permissions, consent, privacy, safety,
uncertainty, model and tool execution boundaries, and the exact meaning of recovery actions.
A run is a workflow execution or saved record. A worker is the app's execution process or session.
The coder and reasoner are model roles. Keep authored values and role identifiers as supplied.
A saved prompt rerun repeats model inference only; tool actions stay off. A trace records performance.
Translate each resource in context. Use the stated plural quantity for its grammar, preserving
count arguments even for one or zero. Shared regional guidance applies across the product,
with native terminology taking precedence for native labels. Return only a JSON object covering
every supplied batch message ID exactly once. Do not include context notes in translated strings.
"""


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return native.fingerprint(compact(value))


def pretty(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def quote_android(value):
    return ('"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("'", "\\'")
            .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + '"')


def check_value(source, value, label):
    native.require(isinstance(value, str), f"Expected translation text for {label}")
    node = ET.Element("string")
    node.text = quote_android(value)
    native.require(native.android_text(node) == value, f"Invalid Android resource text {label}")
    native.require(not any(char in value for char in "\u061c\u200e\u200f"),
                   f"Directional controls in {label}")
    native.check_text(source.value, value, label, source.formatted == "true")
    # Reject values that cannot be serialized into a UTF-8 XML resource.
    value.encode("utf-8")
    ET.fromstring(ET.tostring(node, encoding="utf-8"))


@dataclass(frozen=True)
class Resource:
    value: str
    name: str
    quantity: str | None = None
    formatted: str = "true"


def flatten(strings, plurals, flags, categories=None):
    result = {key: Resource(value, key, formatted=flags[key]) for key, value in strings.items()}
    for name, values in plurals.items():
        for category in QUANTITIES:
            if category not in (categories if categories is not None else values):
                continue
            key = f"{name}_{category}"
            native.require(key not in result, f"Ambiguous flattened resource key {key}")
            result[key] = Resource(values.get(category, values["other"]), name, category)
    return result


def check_receipt(receipt, label):
    native.require(isinstance(receipt, dict) and set(receipt) == RECEIPT_FIELDS,
                   f"Malformed review receipt {label}")
    native.require(isinstance(receipt["model"], str) and receipt["model"] and
                   all(isinstance(receipt[k], str) and native.SHA.fullmatch(receipt[k])
                       for k in ("request", "response")), f"Malformed receipt fingerprints {label}")
    native.require(isinstance(receipt["at"], str) and
                   datetime.fromisoformat(receipt["at"]).utcoffset() is not None,
                   f"Receipt time must include time zone {label}")


@contextmanager
def catalogue_lock():
    # Serialise offline work commands, including independent response batches.
    # The directory remains stable while individual files are replaced.
    descriptor = os.open(native.CONTROL_DIR, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def replace_file(path, content):
    if content is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            temp.chmod(path.stat().st_mode & 0o777 if path.exists() else 0o644)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def save_files(files):
    originals = {path: path.read_bytes() if path.exists() else None for path in files}
    changed = []
    try:
        for path, content in files.items():
            if originals[path] != content:
                replace_file(path, content)
                changed.append(path)
    except OSError:
        for path in reversed(changed):
            replace_file(path, originals[path])
        raise


def xml_bytes(tree):
    ET.indent(tree, space="    ")
    return ('<?xml version="1.0" encoding="utf-8"?>\n' +
            ET.tostring(tree, encoding="unicode") + "\n").encode("utf-8")


class Pack:
    def __init__(self, code, entries):
        native.require(code != "en" and code in entries, f"Unknown translated locale {code}")
        self.code = code
        self.entry = entries[code]
        self.qualified = self.entry["controls"]
        self.guide = native.load(native.CONTROL_DIR / "guidance.json")[code]
        native.require(set(self.guide) == {"shared", "native", "draftModel", "reviewModel"} and
                       all(isinstance(value, str) for value in self.guide.values()) and self.guide["shared"] and
                       self.guide["draftModel"] != self.guide["reviewModel"], f"Invalid locale guidance {code}")
        english = native.read_resources(native.RES / native.resource_directory("en"))
        complete_source = native.source_for_locale(english[0], english[1], native.PLURAL_CATEGORIES)
        self.context = native.load(native.CONTROL_DIR / "context.json")
        native.require(isinstance(self.context, dict), "Expected a native context object")
        context_issues = {
            "missing": sorted(complete_source.keys() - self.context.keys()),
            "obsolete": sorted(self.context.keys() - complete_source.keys()),
            "empty or invalid": sorted(key for key, value in self.context.items()
                                       if not isinstance(value, str) or not value.strip()),
        }
        native.require(not any(context_issues.values()),
                       f"Update native context coverage before exporting changed source resources. {compact(context_issues)}")
        self.source = flatten(*english, categories=self.entry["pluralCategories"])
        self.directory = native.RES / native.resource_directory(code)
        self.target = flatten(*native.read_resources(self.directory))
        self.review_path = native.CONTROL_DIR / "review" / f"{code}.json"
        self.audit = (native.load(self.review_path) if self.review_path.exists()
                      else {"version": 1, "locale": code, "receipts": {}, "rows": {}})
        native.require(set(self.audit) == {"version", "locale", "receipts", "rows"} and
                       self.audit["version"] == 1 and self.audit["locale"] == code, f"Wrong review scope {code}")
        self.rows = self.audit["rows"]
        self.receipts = self.audit["receipts"]
        native.require(isinstance(self.rows, dict) and isinstance(self.receipts, dict), "Malformed review data")
        for row in self.rows.values():
            native.require(isinstance(row, list) and len(row) == 3 and isinstance(row[0], str) and
                           isinstance(row[1], str) and (row[2] is None or isinstance(row[2], str)),
                           "Malformed review row")

    def binding(self, key, target):
        return native.binding(self.code, key, self.source[key].value, self.context[key], target.value)

    def invalid(self, key):
        source, target = self.source[key], self.target[key]
        if replace(source, value=target.value) != target:
            return "Resource type, quantity or formatted attribute changed"
        try:
            check_value(source, target.value, f"{self.code}/{key}")
        except (ValueError, ET.ParseError) as exc:
            return str(exc)
        return None

    def draft_issue(self, key):
        if key not in self.target:
            return "Missing draft"
        return self.invalid(key) or self.author_issue(key)

    def author_issue(self, key):
        row = self.rows.get(key)
        if not row or row[0] != self.binding(key, self.target[key]):
            return "Source, context or translation changed, or author binding missing"
        if row[1] not in self.qualified:
            return "Author no longer qualified"
        return None

    def review_issue(self, key):
        _, author, receipt_id = self.rows[key]
        receipt = self.receipts.get(receipt_id)
        try:
            check_receipt(receipt, f"{self.code}/{key}")
            native.require(receipt_id == digest(receipt)[:32], "Changed receipt identity")
            native.require(receipt["model"] in self.qualified and receipt["model"] != author,
                           "Reviewer no longer qualified or independent")
        except ValueError as exc:
            return str(exc)
        return None

    def status(self):
        result = dict(locale=self.code, total=len(self.source), approved=0, missing=[], invalid={},
                      pending=[], stale={}, obsolete=sorted((self.target.keys() | self.rows.keys()) - self.source.keys()),
                      qualifiedModels=sorted(self.qualified))
        used = {row[2] for row in self.rows.values() if row[2] is not None}
        result["unusedReceipts"] = sorted(self.receipts.keys() - used)
        for key in self.source:
            if key not in self.target:
                result["missing"].append(key)
            elif issue := self.invalid(key):
                result["invalid"][key] = issue
            elif issue := self.author_issue(key):
                result["stale"][key] = issue
            elif self.rows[key][2] is None:
                result["pending"].append(key)
            elif issue := self.review_issue(key):
                result["stale"][key] = issue
            else:
                result["approved"] += 1
        return result

    def model_for(self, phase, key, override=None):
        author = None
        if phase == "review":
            issue = self.draft_issue(key)
            native.require(not issue, f"{key}: {issue}. Redraft before reviewing.")
            author = self.rows[key][1]
        preferred = self.guide["draftModel" if phase == "draft" else "reviewModel"]
        choices = [override] if override is not None else [preferred, *sorted(self.qualified)]
        for model in choices:
            if model in self.qualified and model != author:
                return model
        raise ValueError(f"No qualified independent {phase} model for {self.code}/{key}")

    def other_present(self, resource):
        if resource.quantity is None:
            return True
        other = self.target.get(f"{resource.name}_other")
        return other is not None and other.name == resource.name and other.quantity == "other"

    def envelope(self, phase, model, keys):
        native.require(phase in ("draft", "review") and model in self.qualified, "Invalid phase or model")
        native.require(isinstance(keys, list) and 0 < len(keys) <= MAX_ROWS and
                       all(isinstance(key, str) and key in self.source for key in keys) and
                       len(keys) == len(set(keys)), "Invalid batch keys")
        state = []
        for key in keys:
            self.model_for(phase, key, model)
            source, target = self.source[key], self.target.get(key)
            if phase == "draft" and not self.other_present(source):
                native.require(f"{source.name}_other" in keys,
                               f"Include {source.name}_other in the same new plural batch")
            row = self.rows.get(key)
            state.append([key, asdict(source), self.context[key], asdict(target) if target else None,
                          row, self.receipts.get(row[2]) if row else None])
        scope = dict(version=VERSION, phase=phase, locale=self.code, model=model, keys=keys)
        stamp = digest([scope, self.entry, self.guide, state])
        messages = {}
        for index, key in enumerate(keys):
            source = self.source[key]
            message = dict(resource=key, source=source.value, context=self.context[key],
                           pluralQuantity=source.quantity, formatted=source.formatted == "true")
            if phase == "review":
                message["candidate"] = self.target[key].value
            messages[f"{stamp[:16]}-{index}"] = message
        instructions = INSTRUCTIONS + ("Return a complete translated string for each message ID." if phase == "draft"
                                       else "Independently compare the candidate with English and its context. "
                                            "Return true if it is faithful and natural, otherwise a corrected complete "
                                            "string. Change only what needs correction. Never return false.")
        request = dict(version=VERSION, batch=stamp, phase=phase, model=model,
                       locale={field: self.entry[field] for field in ("code", "name", "dir", "pluralCategories")},
                       guidance={field: self.guide[field] for field in ("shared", "native")},
                       instructions=instructions, messages=messages)
        return dict(**scope, stateSha256=stamp, request=request, requestSha256=digest(request))

    def selected_keys(self, phase, keys=None, all_keys=False):
        if keys is not None:
            native.require(len(keys) == len(set(keys)) and set(keys) <= self.source.keys(),
                           "Duplicate or unknown resource key")
            selected = set(keys)
        elif all_keys:
            selected = self.source.keys()
        else:
            changes = self.status()
            if phase == "draft":
                selected = set(changes["missing"]) | changes["invalid"].keys() | {
                    key for key in changes["stale"] if self.draft_issue(key)}
            else:
                selected = set(changes["pending"]) | {
                    key for key in changes["stale"] if not self.draft_issue(key)}
        return [key for key in self.source if key in selected]

    def batches(self, phase, keys, override, limit):
        native.require(1 <= limit <= MAX_ROWS, f"Choose a batch limit from 1 to {MAX_ROWS}")
        groups = defaultdict(dict)
        for key in keys:
            source = self.source[key]
            model = self.model_for(phase, key, override)
            unit = source.name if phase == "draft" and not self.other_present(source) else key
            groups[model].setdefault(unit, []).append(key)
        for model, units in groups.items():
            chunk = []
            for unit_keys in units.values():
                native.require(len(unit_keys) <= limit, "Increase batch limit to keep new plural quantities together")
                if chunk and len(chunk) + len(unit_keys) > limit:
                    yield self.envelope(phase, model, chunk)
                    chunk = []
                chunk.extend(unit_keys)
            if chunk:
                yield self.envelope(phase, model, chunk)

    def checked_batch(self, batch):
        expected = self.envelope(batch["phase"], batch["model"], batch["keys"])
        native.require(compact(batch) == compact(expected), "Stale or changed batch. Export again.")
        return expected

    def apply(self, batch, reply):
        batch = self.checked_batch(batch)
        native.require(isinstance(reply, dict) and
                       set(reply) == {"model", "at", "requestSha256", "responseSha256", "status", "finish", "text"},
                       "Unexpected response envelope fields")
        raw = reply["text"]
        native.require(reply["status"] == 200 and reply["finish"] in ("stop", "end_turn"),
                       "Incomplete provider response")
        native.require(reply["model"] == batch["model"] and reply["requestSha256"] == batch["requestSha256"] and
                       isinstance(raw, str) and reply["responseSha256"] == native.fingerprint(raw),
                       "Wrong model or response fingerprint")
        proof = dict(model=reply["model"], at=reply["at"], request=reply["requestSha256"],
                     response=reply["responseSha256"])
        check_receipt(proof, "reply")
        receipt_id = digest(proof)[:32]
        native.require(receipt_id not in self.receipts, "Duplicate reviewer receipt")
        text = raw.strip()
        if text.startswith("```"):
            # Accept a single fenced JSON object while retaining the exact
            # provider text, including the fences, in the response fingerprint.
            lines = text.splitlines()
            native.require(len(lines) >= 3 and lines[0].lower() in {"```", "```json"} and lines[-1] == "```",
                           "Expected a single JSON response")
            text = "\n".join(lines[1:-1])
        decisions = json.loads(text, object_pairs_hook=native.unique_object)
        messages = batch["request"]["messages"]
        native.require(isinstance(decisions, dict) and set(decisions) == set(messages), "Response key set differs")
        new_target, new_rows = dict(self.target), dict(self.rows)
        approved = False
        for ident, message in messages.items():
            key, answer = message["resource"], decisions[ident]
            if batch["phase"] == "review" and answer is True:
                new_rows[key] = [self.binding(key, self.target[key]), self.rows[key][1], receipt_id]
                approved = True
            else:
                check_value(self.source[key], answer, f"{self.code}/{key}")
                if batch["phase"] == "review":
                    native.require(answer != self.target[key].value, f"Return true or a changed translation for {key}")
                resource = replace(self.source[key], value=answer)
                new_target[key] = resource
                new_rows[key] = [self.binding(key, resource), batch["model"], None]
        self.target, self.rows = new_target, new_rows
        if approved:
            self.receipts[receipt_id] = proof
        self.save()

    def prune(self):
        changes = self.status()
        if not changes["obsolete"] and not changes["unusedReceipts"]:
            return
        for key in changes["obsolete"]:
            self.target.pop(key, None)
            self.rows.pop(key, None)
        self.save()

    def save(self):
        # Translated string/plural files are generated catalogues. Refuse layouts
        # where rewriting them could erase unrelated Android resource definitions.
        expected_tags = {"strings.xml": "string", "plurals.xml": "plurals"}
        for path in self.directory.glob("*.xml"):
            root = ET.parse(path).getroot()
            if path.name in expected_tags:
                native.require(root.tag == "resources" and all(node.tag == expected_tags[path.name] for node in root),
                               f"Unexpected resource definitions in {path.name}")
            else:
                native.require(all(node.tag not in {"string", "plurals"} for node in root),
                               f"Move translated strings/plurals from {path.name} into generated catalogues")
        strings = ET.Element("resources")
        plurals = ET.Element("resources")
        groups = {}
        for key in dict.fromkeys([*self.source, *self.target]):
            if key not in self.target:
                continue
            resource = self.target[key]
            if resource.quantity is None:
                node = ET.SubElement(strings, "string", name=resource.name)
                if resource.formatted != "true":
                    node.set("formatted", resource.formatted)
                node.text = quote_android(resource.value)
            else:
                groups.setdefault(resource.name, {})[resource.quantity] = resource.value
        string_names = {node.get("name") for node in strings}
        native.require(not (string_names & groups.keys()), "Prune obsolete resources with conflicting types first")
        for name, values in groups.items():
            native.require("other" in values, f"Plural {name} lacks other")
            node = ET.SubElement(plurals, "plurals", name=name)
            for quantity in QUANTITIES:
                if quantity in values:
                    ET.SubElement(node, "item", quantity=quantity).text = quote_android(values[quantity])
        used = {row[2] for row in self.rows.values() if row[2] is not None}
        self.audit["rows"] = self.rows
        self.receipts = {key: receipt for key, receipt in self.receipts.items() if key in used}
        self.audit["receipts"] = self.receipts
        # Write review evidence last. A crash between replacements leaves a
        # resource/evidence mismatch that the offline checker detects.
        save_files({self.directory / "strings.xml": xml_bytes(strings),
                    self.directory / "plurals.xml": xml_bytes(plurals),
                    self.review_path: pretty(self.audit).encode("utf-8")})


def export(pack, args):
    keys = pack.selected_keys(args.phase, args.key, args.all)
    batches = list(pack.batches(args.phase, keys, args.model, args.limit))
    args.directory.mkdir(parents=True, exist_ok=True)
    native.require(not any(args.directory.iterdir()), "Export into an empty directory")
    for index, batch in enumerate(batches, 1):
        path = args.directory / f"{index:04d}.json"
        with path.open("x", encoding="utf-8") as stream:
            stream.write(pretty(batch))
        print(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="Report missing, invalid, pending, stale and obsolete messages")
    status.add_argument("locale", nargs="?")
    prune = sub.add_parser("prune", help="Remove obsolete translated resources and their evidence")
    prune.add_argument("locale")
    send = sub.add_parser("export", help="Export changed resource batches for drafting or independent review")
    send.add_argument("phase", choices=("draft", "review"))
    send.add_argument("locale")
    send.add_argument("directory", type=Path)
    select = send.add_mutually_exclusive_group()
    select.add_argument("--key", action="append", help="Select one resource key (repeatable)")
    select.add_argument("--all", action="store_true", help="Include approved resources")
    send.add_argument("--model", help="Override the preferred model with a qualified full model identity")
    send.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help=f"Maximum messages per batch (up to {MAX_ROWS})")
    request = sub.add_parser("request", help="Print the still-current provider-neutral request JSON")
    request.add_argument("batch", type=Path)
    apply = sub.add_parser("apply", help="Validate and apply a normalized response to a still-current batch")
    apply.add_argument("batch", type=Path)
    apply.add_argument("reply", type=Path)
    args = parser.parse_args(argv)
    try:
        with catalogue_lock():
            entries = native.check_manifest()
            if args.command == "status":
                locales = [args.locale] if args.locale else sorted(entries.keys() - {"en"})
                print(pretty([Pack(code, entries).status() for code in locales]), end="")
            elif args.command in ("request", "apply"):
                batch = native.load(args.batch)
                pack = Pack(batch["locale"], entries)
                if args.command == "request":
                    print(compact(pack.checked_batch(batch)["request"]))
                else:
                    pack.apply(batch, native.load(args.reply))
            elif args.command == "prune":
                Pack(args.locale, entries).prune()
            else:
                export(Pack(args.locale, entries), args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError) as exc:
        parser.exit(1, f"Native translation work failed: {exc}\n")


if __name__ == "__main__":
    main()
