#!/usr/bin/env python3
"""Offline Android locale coverage, format contracts and independent review bindings."""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import unicodedata
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[2]
ANDROID = ROOT / "apps/android"
RES = ANDROID / "app/src/main/res"
CONTROL_DIR = ANDROID / "locales"
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"
SHA = re.compile(r"[0-9a-f]{64}")
FORMAT = re.compile(r"%(?:[1-9][0-9]*\$[sd]|%)")
DIRECTION_CONTROL = re.compile(r"[\u202a-\u202e\u2066-\u2069]")
PRODUCT_NAME = re.compile(r"trollm", re.IGNORECASE)
PLURAL_CATEGORIES = {"zero", "one", "two", "few", "many", "other"}
PROTECTED = re.compile(
    r"Summary-30|SHA-?256|GGUF|JSONL|JSON|OAuth|E2LLM|MLflow|EvalHub|Perfetto|"
    r"BitNet|QAIRT|HTP|MCP|HTTPS|HTTP|ZIP|MiB|KiB|nWh|µAh"
)
SCRIPT_NAMES = {
    "ar": ("ARABIC",), "fa-IR": ("ARABIC",), "ur-PK": ("ARABIC",),
    "he": ("HEBREW",), "bn": ("BENGALI",), "hi-IN": ("DEVANAGARI",),
    "mr-IN": ("DEVANAGARI",), "ta-IN": ("TAMIL",), "te-IN": ("TELUGU",),
    "th-TH": ("THAI",), "ru": ("CYRILLIC",), "uk": ("CYRILLIC",),
    "ja": ("HIRAGANA", "KATAKANA", "CJK"), "zh-Hans": ("CJK",), "ko": ("HANGUL",),
    "uz-Latn-UZ": ("LATIN",),
}
KNOWN_NON_LATIN_SCRIPTS = frozenset(name for names in SCRIPT_NAMES.values() for name in names) - {"LATIN"}
# Standalone technical abbreviations and immutable authored names are legitimate
# Latin tokens. An ordinary multiword message still needs actual target-script
# text, not a romanized transliteration or an English duplicate.
TECHNICAL_LABELS = re.compile(
    r"Summarize text|Check a total|Summary-30|camp\.trollm\.im|trollm|insitu|"
    r"SHA-?256|GGUF|JSONL|JSON|OAuth|E2LLM|MLflow|EvalHub|Perfetto|BitNet|QAIRT|HTP|"
    r"MCP|HTTPS|HTTP|ZIP|MiB|KiB|nWh|µAh|Top P|Top-p|top-p|llama\.cpp|BitNet I2_S|"
    r"Bearer|OpenGL ES|Vulkan|CPU|RAM|PSS|RSS|ABIs?|URL|ID|Android|Qualcomm|Genie|"
    r"GGUF|API|MB|GB|TB|PB|EB|kB|ms|ns|µs|mV|mA|°C",
    re.IGNORECASE,
)



def resource_directory(tag):
    """Android's canonical physical resource qualifier for a supported locale tag."""
    if tag == "en":
        return "values"
    if tag == "he":
        return "values-iw"
    if tag == "id-ID":
        return "values-in-rID"
    return "values-b+" + tag.replace("-", "+")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(items):
    result = {}
    for key, value in items:
        require(key not in result, f"Duplicate JSON key {key}")
        result[key] = value
    return result


def load(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)


def fingerprint(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def binding(locale, key, source, context, target):
    return fingerprint("\0".join((locale, key, source, context, target)))


def android_text(node):
    """Decode the supported Android resource spelling independently of XML."""
    require(not len(node), f"Unexpected resource markup in {node.tag}")
    text = node.text or ""
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1]
    else:
        text = text.strip()
    escapes = {"n": "\n", "r": "\r", "t": "\t", "'": "'", '"': '"', "\\": "\\"}
    result = []
    index = 0
    while index < len(text):
        character = text[index]
        index += 1
        if character == "\\":
            require(index < len(text) and text[index] in escapes,
                    "Unsupported Android string escape")
            character = escapes[text[index]]
            index += 1
        result.append(character)
    value = "".join(result)
    require(value.strip(), "Empty Android message")
    require(DIRECTION_CONTROL.search(value) is None, "Directional controls in translation resource")
    require(all(ord(char) >= 32 or char in "\n\t" for char in value),
            "Unexpected control in translation resource")
    return value


def read_resources(directory):
    strings = {}
    plurals = {}
    formatted_flags = {}
    for path in sorted(directory.glob("*.xml")):
        for node in ET.parse(path).getroot():
            if node.tag not in {"string", "plurals"}:
                continue
            name = node.attrib["name"]
            require(name not in strings and name not in plurals,
                    f"Duplicate resource {name} in {directory.name}")
            if node.tag == "string":
                strings[name] = android_text(node)
                formatted_flags[name] = node.get("formatted", "true")
            else:
                values = {}
                for item in node:
                    category = item.get("quantity")
                    require(item.tag == "item" and category in PLURAL_CATEGORIES and category not in values,
                            f"Invalid plural item {name}/{category}")
                    values[category] = android_text(item)
                require("other" in values, f"Plural {name} lacks other")
                plurals[name] = values
    return strings, plurals, formatted_flags


def numeric_literals(text):
    # Compare technical thresholds independent of script digits and decimal
    # typography. Format placeholders remain a separate, exact contract.
    text = FORMAT.sub("", text)
    normalized = "".join(str(unicodedata.decimal(char)) if char.isdecimal() else char for char in text)
    return [number.replace(",", ".").replace("٫", ".")
            for number in re.findall(r"[0-9]+(?:[.,٫][0-9]+)?", normalized)]


def check_script(source, target, label):
    locale = label.split("/", 1)[0]
    # Native resources carry public prose plus protected Latin identifiers.
    # A foreign script in a locale needs explicit authoring review.
    for char in target:
        if not unicodedata.category(char).startswith("L"):
            continue
        script = unicodedata.name(char, "").split(" ", 1)[0]
        if script in KNOWN_NON_LATIN_SCRIPTS:
            require(script in SCRIPT_NAMES.get(locale, ()), f"Unexpected script {label}")
    if locale == "zh-Hans":
        require(not any(char in target for char in "體國語數據權連線記錄證網頁複驗刪儲導裝設啟閉請戶選擇執檔歷發讀寫錯誤標籤"),
                f"Traditional character in Simplified Chinese {label}")
    english = TECHNICAL_LABELS.sub("", FORMAT.sub("", source))
    english_letters = [char for char in english if char.isascii() and char.isalpha()]
    if not english_letters:
        return
    # A localized numeric interval may use a punctuation range separator
    # instead of a word, while preserving both exact endpoint arguments.
    if label.rsplit("/", 1)[-1] in {"timeline_start_end", "value_to_value", "value_of_value_value"}:
        remainder = FORMAT.sub("", target)
        if not any(char.isalpha() for char in remainder) and any(char in "~～〜–—−/／" for char in remainder):
            return
    if locale in SCRIPT_NAMES:
        letters = [char for char in TECHNICAL_LABELS.sub("", FORMAT.sub("", target))
                   if unicodedata.category(char).startswith("L")]
        native_letters = sum(any(name in unicodedata.name(char, "") for name in SCRIPT_NAMES[locale])
                             for char in letters)
        require(native_letters >= min(4, max(1, len(english_letters) // 10)),
                f"Missing expected native script {label}")
        if len(english_letters) > 30:
            require(native_letters * 3 >= len(letters), f"Implausible native script coverage {label}")
    if locale != "en" and len(english_letters) > 24:
        require(source.strip() != target.strip(), f"Untranslated English prose {label}")


def check_text(source, target, label, formatted=True):
    require(Counter(FORMAT.findall(source)) == Counter(FORMAT.findall(target)),
            f"Changed format placeholders {label}")
    if formatted and FORMAT.search(source):
        require("%" not in FORMAT.sub("", target), f"Unescaped percent {label}")
    else:
        require(sum(source.count(symbol) for symbol in "%٪％") ==
                sum(target.count(symbol) for symbol in "%٪％"), f"Changed literal percent {label}")
    require(PRODUCT_NAME.findall(source) == PRODUCT_NAME.findall(target),
            f"Changed lowercase trollm brand {label}")
    if not re.search(r"(?<![A-Za-z])troll(?![A-Za-z])", source, flags=re.IGNORECASE):
        require(not re.search(r"(?<![A-Za-z])troll(?![A-Za-z])", target, flags=re.IGNORECASE), f"Unexpected troll wording {label}")
    require(all(source.count(token) == target.count(token) for token in
                ("camp.trollm.im", "insitu", "Summarize text", "Check a total")),
            f"Changed support identity or authored starter title {label}")
    require(Counter(token.replace("SHA256", "SHA-256") for token in PROTECTED.findall(source)) ==
            Counter(token.replace("SHA256", "SHA-256") for token in PROTECTED.findall(target)),
            f"Changed protected protocol, name or unit {label}")
    if re.search(r"\bworkers?\b", source, re.IGNORECASE):
        worker_terms = {
            "zh-Hans": r"小帮手|工人", "sw": r"\b(?:mfanyakazi|msaidizi|wafanyakazi|wasaidizi)\b",
            "ta-IN": r"பணியாளர்", "fa-IR": r"کارگر", "he": r"\b(?:העובד|עובד|עובדים)\b",
            "pt": r"\b(?:ajudante|trabalhador|trabalhadores)\b", "pt-BR": r"\b(?:ajudante|trabalhador|trabalhadores)\b",
            "id-ID": r"\bpekerja\b", "ms-MY": r"\bpekerja\b",
        }
        expression = worker_terms.get(label.split("/", 1)[0])
        require(not expression or re.search(expression, target, re.IGNORECASE) is None,
                f"Runtime worker rendered as a person or mascot {label}")
    if label.startswith("bn/") and re.search(r"\bruns?\b|\breruns?\b", source, re.IGNORECASE):
        # চালান is an imperative (and can also denote an invoice). A workflow
        # execution is a noun রান, so reject common inflected noun misreadings.
        require(not re.search(r"চালান(?:ের|টি|গুলো|গুলি|কে|ে|র)", target),
                f"Bengali run noun mistranslated {label}")
    require(source.count("\n") == target.count("\n"), f"Changed line breaks {label}")
    check_script(source, target, label)
    if (label.rsplit("/", 1)[-1] in {"benchmark_safety", "benchmark_safety_reserve", "benchmark_profile_settings"}
            or label.rsplit("/", 1)[-1].startswith("benchmark_time_budget_")):
        require(Counter(numeric_literals(source)) == Counter(numeric_literals(target)),
                f"Changed benchmark safety or profile literal {label}")
    require(source[:1].isspace() == target[:1].isspace() and
            source[-1:].isspace() == target[-1:].isspace(), f"Changed boundary whitespace {label}")


def check_manifest():
    manifest = load(CONTROL_DIR / "manifest.json")
    require(manifest["version"] == 1 and manifest["default"] == "en", "Native locale manifest version")
    require(SHA.fullmatch(manifest["siteManifestSha256"]), "Missing website manifest fingerprint")
    entries = {entry["code"]: entry for entry in manifest["locales"]}
    require(len(entries) == len(manifest["locales"]) == 29, "Expected 29 distinct language packs")
    rtl = {tag for tag, entry in entries.items() if entry["dir"] == "rtl"}
    require(rtl == {"ar", "fa-IR", "he", "ur-PK"}, "Unexpected RTL languages")
    require("en" in entries and "ja" in entries, "English or Japanese language missing")
    for tag, entry in entries.items():
        categories = set(entry["pluralCategories"])
        require("other" in categories and categories <= PLURAL_CATEGORIES,
                f"Invalid plural category declaration {tag}")
        if tag == "en":
            continue
        require(len(entry["controls"]) >= 2, f"Missing independent controls for {tag}")
        for proof in entry["controls"].values():
            require(proof["cases"] >= 4 and proof["passed"] == proof["cases"] and
                    proof["expectedAnswersSha256"] == proof["actualAnswersSha256"] and
                    all(SHA.fullmatch(proof[key]) for key in ("input", "request", "response", "expectedAnswersSha256")),
                    f"Malformed or unsuccessful language control proof for {tag}")
    android_config = ET.parse(RES / "xml/locales_config.xml").getroot()
    declared = [element.get(ANDROID_NS + "name") for element in android_config]
    require(len(set(declared)) == len(declared) and set(declared) == set(entries),
            "Android locale configuration differs from language manifest")
    picker = (ANDROID / "app/src/main/java/com/trollm/app/ui/LanguagePicker.kt").read_text()
    choices = re.findall(r'AppLanguage\("([^"]+)", "([^"]+)"\)', picker)
    require(dict(choices) == {tag: entry["name"] for tag, entry in entries.items()} and
            len(choices) == len(entries), "Native language picker differs from language manifest")
    application = ET.parse(ANDROID / "app/src/main/AndroidManifest.xml").getroot().find("application")
    require(application.get(ANDROID_NS+"supportsRtl") == "true" and
            application.get(ANDROID_NS+"localeConfig") == "@xml/locales_config",
            "Manifest must declare RTL and the app locale configuration")
    gradle = (ANDROID / "app/build.gradle.kts").read_text()
    require(re.search(r"language\s*\{\s*enableSplit\s*=\s*false", gradle),
            "Language resources must be installed with the app bundle")
    return entries


def source_for_locale(strings, plurals, categories):
    result = dict(strings)
    for name, values in plurals.items():
        for category in categories:
            result[f"{name}_{category}"] = values.get(category, values["other"])
    return result


def check_review(tag, entries, source, target, contexts):
    review = load(CONTROL_DIR / "review" / f"{tag}.json")
    require(review["version"] == 1 and review["locale"] == tag, f"Wrong review scope {tag}")
    require(set(review["rows"]) == set(source), f"Review coverage differs from {tag} resources")
    receipts = review["receipts"]
    used = set()
    for key, row in review["rows"].items():
        require(isinstance(row, list) and len(row) == 3, f"Malformed review row {tag}/{key}")
        digest, author, receipt_id = row
        require(digest == binding(tag, key, source[key], contexts[key], target[key]),
                f"Stale review binding {tag}/{key}")
        require(receipt_id in receipts, f"Missing reviewer receipt {tag}/{key}")
        receipt = receipts[receipt_id]
        require(receipt_id == fingerprint(json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")))[:32],
                f"Review receipt identity differs {tag}/{key}")
        require(receipt["model"] != author and receipt["model"] in entries[tag]["controls"] and
                author in entries[tag]["controls"], f"Unqualified or non-independent review {tag}/{key}")
        require(all(SHA.fullmatch(receipt[field]) for field in ("request", "response")),
                f"Malformed review receipt {tag}/{key}")
        require(datetime.fromisoformat(receipt["at"]).tzinfo is not None,
                f"Review receipt has no time zone {tag}/{key}")
        used.add(receipt_id)
    require(used == set(receipts), f"Unused review receipts {tag}")


def check_all(*, review=True, locales=None):
    entries = check_manifest()
    strings, plurals, flags = read_resources(RES / "values")
    require(strings and plurals, "English native catalogue is empty")
    contexts = load(CONTROL_DIR / "context.json")
    complete_source = source_for_locale(strings, plurals, PLURAL_CATEGORIES)
    require(set(contexts) == set(complete_source) and
            all(isinstance(value, str) and value.strip() for value in contexts.values()),
            "Native catalogue review context coverage differs from English resources")
    languages = set(entries) - {"en"}
    if locales is None:
        actual = {p.name for p in RES.iterdir() if p.is_dir() and
                  (p.name.startswith("values-b+") or p.name in {"values-iw", "values-in-rID"})}
        require(actual == {resource_directory(tag) for tag in languages},
                "Locale resource directories differ from language manifest")
    result = {"en": len(strings) + sum(len(values) for values in plurals.values())}
    for tag in sorted(locales or languages):
        require(tag in languages, f"Unsupported locale {tag}")
        entry = entries[tag]
        folder = RES / resource_directory(tag)
        translated, translated_plurals, translated_flags = read_resources(folder)
        require(set(translated) == set(strings), f"String key coverage differs for {tag}")
        require(set(translated_plurals) == set(plurals), f"Plural key coverage differs for {tag}")
        categories = set(entry["pluralCategories"])
        expected = source_for_locale(strings, plurals, categories)
        target = dict(translated)
        for name, values in translated_plurals.items():
            require(set(values) == categories, f"Plural categories differ for {tag}/{name}")
            target.update({f"{name}_{category}": value for category, value in values.items()})
        require(set(target) == set(expected), f"Flattened native catalogue differs for {tag}")
        for key, text in expected.items():
            check_text(text, target[key], f"{tag}/{key}", flags.get(key, "true") == "true")
        for key, flag in flags.items():
            require(translated_flags[key] == flag, f"Formatted resource attribute differs for {tag}/{key}")
        if review:
            check_review(tag, entries, expected, target, contexts)
        result[tag] = len(target)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--locale", action="append", help="Validate only selected locale(s)")
    args = parser.parse_args()
    for language, messages in check_all(locales=args.locale).items():
        print(f"{language}: {messages} native messages")
