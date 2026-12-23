# Native Android language resources

trollm uses Android's per-app language preference on API 33 and later.
The app's library has a Settings menu with Language. Follow system uses
the Android profile's language list. Each explicitly supported language is
shown by its autonym. Android Settings can change the same preference.

A language change updates the native interface, including notifications,
permissions and run status. The shared editor and upstream Perfetto viewer
use their independently pinned interface assets. Authored flow titles,
input, instructions, prompts, model files and saved results keep their
original values. Model language support varies. Try a short example in
the desired language before relying on a flow.

The manifest records the same 29 language tags as the website, including
English and Japanese. Arabic, Persian, Hebrew and Urdu use right-to-left
native layout. All translations are packaged in the APK and app bundle
so the language choice works offline. Android's configuration callbacks
keep the current activity, its Compose state and its embedded viewer
sessions while the native interface changes direction and language.

## Maintain the catalogue

Edit the authoritative English resources in
[values](../app/src/main/res/values/). Each translated resource directory
contains generated `strings.xml` and `plurals.xml` catalogues. Most use
Android's `values-b+…` qualifiers. Hebrew uses `values-iw` and Indonesian
uses `values-in-rID` for Android resource matching, with canonical `he`
and `id-ID` tags in the manifest, picker and review files. Keep the app
locale configuration and the [autonym picker](../app/src/main/java/com/trollm/app/ui/LanguagePicker.kt)
in sync with [manifest.json](manifest.json). The manifest also records the
website's blinded language control fingerprints, passed model identities
and the plural categories required for each language.

The context for each English resource and each plural category is recorded in
[context.json](context.json). When a resource changes, update the wording and
context, and obtain a new translation and independent review. The
[guidance snapshot](guidance.json) records the shared website guidance,
native terminology and preferred models for each translated locale.
Reviewers receive only the public native messages, their scope and the
candidate translations. They must preserve format placeholders, exact
technical values, the lowercase Latin brand `trollm`, authored starter
titles and the meaning of permissions, privacy, recovery, uncertainty and
safety. Review a standalone troll in context. If the literal word carries
abusive or insulting meaning, describe the friendly mascot by appearance.

### Offline handoff

From the repository root, use Python 3.11 or later on the Linux development
host. The tool reads the English resources, contexts, language manifest,
guidance and review files in the current checkout.

```sh
python3 scripts/android/native_locale_work.py status fr
python3 scripts/android/native_locale_work.py export draft fr /tmp/native-fr-draft
python3 scripts/android/native_locale_work.py request /tmp/native-fr-draft/0001.json
```

Omit the locale from `status` to report every translated language. If a new
or removed English resource leaves the context catalogue incomplete, the
command lists the missing and obsolete context keys to fix first. By default,
`export draft` selects missing, invalid or stale drafts. `export review`
selects current drafts awaiting approval, including those whose previous
reviewer lost qualification. Both commands support `--key RESOURCE_NAME`
(repeatable), `--all`, `--limit N` and `--model MODEL_ID`. Plural keys use
`resource_name_quantity` and a new plural must include its `other`
quantity in the same draft batch. The model identity must have passed that
locale's control panel. Reviewers must be independent of the draft author.
The tool chooses the preferred qualified model or another qualified model
when the preferred reviewer authored the draft.

Export into a fresh directory. Keep each numbered batch JSON locally as the
record of the exact work requested. The `request` command verifies that the
batch is still current and prints the public request JSON. Use that JSON
with the approved ODH model, including its instructions, locale-specific
guidance, source, context and candidate (for review). The response must be
one JSON object with the exact message IDs in the request's `messages`
object (a single Markdown JSON fence is also accepted). A draft contains
one translated string per ID. A review contains
`true` for an accepted string or the complete corrected string. A
correction becomes a draft attributed to that reviewer and requires a new
independent review.

Normalize each completed provider response into a local JSON file with
these fields.

| Field | Value |
| --- | --- |
| `model` | Actual full model identity reported by the provider |
| `at` | Response time as ISO 8601 with a time zone |
| `requestSha256` | `requestSha256` from the local batch JSON |
| `text` | Exact response text containing the JSON message decisions |
| `responseSha256` | SHA-256 of the UTF-8 bytes of `text` |
| `status` | HTTP status, `200` for a successful response |
| `finish` | Complete response marker, `stop` or `end_turn` |

For example, compute the response fingerprint in Python with
`hashlib.sha256(text.encode("utf-8")).hexdigest()`. Apply the normalized
reply to its original batch, then repeat the same request/apply steps for
review batches.

```sh
python3 scripts/android/native_locale_work.py apply /tmp/native-fr-draft/0001.json /tmp/reply.json
python3 scripts/android/native_locale_work.py export review fr /tmp/native-fr-review
python3 scripts/android/native_locale_work.py status fr
```

Each apply validates all response keys, the qualified model identity,
fingerprints, format contracts and the current batch state before writing
resources and review evidence. It rejects batches affected by changes to
the source, context, draft, guidance, panel controls or earlier decisions.
Unrelated batches can still apply. Drafts awaiting approval have a null
review receipt and fail the release catalogue check. If someone edits a
translation directly, its existing approval becomes stale; redraft it
through a qualified model. For a removed English resource, also remove its
context entries, then run `prune LOCALE` to remove the obsolete translations
and receipts. Avoid editing catalogue files externally during an apply.

When shared language guidance changes, update the snapshot and obtain
fresh blinded control results. When terminology or formatting rules for a
message change, update its context too so earlier review bindings expire.
Keep the request and response files for the maintainer's review. The
tool has no network transport or credential access. Its receipts are
records of the supplied response metadata and fingerprints.

The review file for each language binds each target value to its English
source, context, author model and independent reviewer receipt. Only models
that passed that language's existing control panel count as qualified.
A changed translation requires an independent review. The receipt records
a request fingerprint, response fingerprint, provider identity and time.
No provider credentials or responses containing private content belong in
the application repository.

Android formats the resource arguments in the selected locale. Use
positional arguments, for example `%1$s` and `%2$d`. Use native quantity
resources for counts. Pass identifiers and authored values as arguments
without translating the values. Store error categories and original evidence
separately from native presentation text. Keep directional controls out of
translation resources. The native display isolates mixed-script arguments
while preserving the original source values for input, copying and export.

Plain JVM presentation tests use the existing English fallback so the
same rendering logic can be checked without Android resource services.

Run the offline catalogue and binding checks from the repository root.

```sh
python3 scripts/android/check_native_locales.py
python3 -m unittest discover -s scripts/android -p 'test_native_locales.py'
python3 -m unittest discover -s scripts/android -p 'test_native_locale_work.py'
```

Android compilation also checks resource syntax. Debug builds enable the
Android pseudolocales for expansion and direction testing. Release builds
advertise only the language tags in the manifest.

## Device qualification

Check the ordinary APK on API 33 and a current supported Android device.
Exercise both app and Android Settings language changes, Follow system and
returning to English through the autonym picker. Check a small phone, large
text, both orientations, keyboard entry and TalkBack focus. Open the library,
flow setup, local run, saved result, diagnostics, prompt rerun, direct tool
flow, model-warning and report review screens. Include all four
right-to-left locales and Japanese script shaping.

During a locale switch, preserve authored input, active worker identity,
download state, paused progress, selected revision and the currently open
timeline. Verify that a language change cannot issue a Start, Resume or tool
call. Recreate the activity during browser sign-in, cancel the browser
return and verify that the cancelled grant cannot report success or remove
a newer grant. Repeat with a populated upgraded installation when qualifying
the signed release.

Keep a selected mixed-script identifier and the original report available
for copy. Check that increasing time axes and measured values retain
their meaning in right-to-left layouts. Compare saved native evidence and
exported files across the language change. The embedded editor and
Perfetto viewer should remain available in their own interface direction.
The offline checker establishes resource coverage, matching arguments and
review bindings. Actual rendering, accessibility and lifecycle acceptance
require device checks.
