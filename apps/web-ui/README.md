# Browser language support

The Desktop and Flow Editor builds share the menu, language resolution and
message formatter here. Each build reads its own English catalogue and the
translations beside it. Keep the repository layout when running Vite.

- [Desktop messages](../desktop/web/src/locales/en.json)
- [Editor, Review and Traces messages](../flow-review/web/src/locales/en.json)
- [Language codes, native names, directions and aliases](manifest.json)

Both menus follow the same language list as Camp and the manuals. A browser
language can move a suggestion to the front. Only an explicit choice changes
the interface. The preference key is `trollm.ui.language`. Storage failures
leave the current tab usable. Both interfaces use the device’s installed fonts.

The exact HTTPS origins for Camp and the main site can also share
`__Secure-trollm-language`. The cookie holds a single canonical code, expires
after 180 days and takes precedence over local storage. Other origins use only
their own local storage. The APK editor takes its language from the Android
initialization message and has no independent menu or language preference.

## Changing interface text

Add a message to the relevant English JSON and all of its translations.
Use named placeholders such as `{name}`. Pass values to `t` once at render
time. For a link, use `parts` with a React child supplied by the component.
Translations cannot supply HTML, destination URLs or event handlers. Use
`notice` with `useNotice` for a message that can remain visible across a
language change. Keep diagnostic payloads, source files, instructions and
user data as literal values.

Vite includes the catalogues in local static assets. The menu offers a
language only when the application has every required string. Release tests
require the full set of 29. Follow the [Desktop](../desktop/README.md) and
[editor](../flow-review/web/README.md) build and browser test instructions.

## Keep the instructions in step with the receiving device

The editor quotes the buttons in Android and Desktop when explaining
how to import a flow, pair a phone or record a trace. The
[control names](../flow-review/web/src/product-controls.json) come
from the receiving applications. For example, `{measurements}` displays
the Android **Measurements only** setting in the chosen language.
Translators can move this placeholder within a sentence. They should
leave the button text to the receiving application.

After changing one of those buttons, refresh its references from the
repository root and check the result.

```sh
python3 -IB scripts/web_locales.py --sync-controls
python3 -IB scripts/web_locales.py
python3 -IB scripts/test_web_locales.py
```

Check the same language on both devices. In right-to-left languages the
arrows between menu items reverse direction. A stale link label fails
the offline check. The build uses the checked-in file and needs no
access to another installation.

## Review one label

Run the offline tool from the repository root. For example, after
editing an English Desktop label, check the French catalogue. Add context
to `NOTES` in [the offline tool](../../scripts/web_locales.py) for ambiguous
actions. For instance, declining cancellation leaves a paused run paused.
Changing a note reopens just that message in the affected product. A local
edit is a draft. Export just the next review batch to a new, private
directory.

```sh
python3 -IB scripts/web_locales.py desktop fr
python3 -IB scripts/web_locales.py desktop fr --edit ui.language 'Langue de l’interface'
work=$(mktemp -d)
python3 -IB scripts/web_locales.py desktop fr --export review > "$work/request.json"
```

Use `flow-review` for the other catalogue. To draft missing translations,
export `draft` first. Only send the public strings and context to the
qualified model named in the batch. Keep local paths, accounts, test
results and user-authored content out. The tool makes no network requests.

A normalized reply has [the same envelope as an Android
reply](../android/locales/README.md). For this tool, `requestSha256` is
the SHA-256 of the whole exported JSON object serialized as sorted,
compact UTF-8 JSON without ASCII escapes. Use `web_locales.digest` for
that serialization. Verify the separate transport fingerprint before
normalizing. Keep the exact reply text and its UTF-8 fingerprint.

```sh
python3 -IB scripts/web_locales.py desktop fr --apply "$work/request.json" "$work/reply.json"
python3 -IB scripts/web_locales.py desktop fr
python3 -IB scripts/web_locales.py
```

Repeat until all messages are approved. A correction by a reviewer is
another draft and needs a different qualified reviewer. Commit the
catalogues and the matching `web/locales/review/` records together.
A changed English message, stale translation, lost placeholder or
self-approval fails the offline release check.
