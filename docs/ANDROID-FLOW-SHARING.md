# Share into a flow on Android

Have a note open in another app? In trollm 2.1 you can send it straight to
the summary starter. Select the passage, tap Android’s **Share**, then choose
**trollm**.

1. In **Open shared input**, choose **Summarize text**. trollm offers the
   installed flows that accept what you shared.
2. Read the passage on the setup screen. You can edit it, prepare the model
   and tap **Start run** when it looks right. You can also return to the
   library before starting the worker.
3. Read the answer. **Share result** opens Android’s chooser so you can send
   it to another app. **Copy answer** is also available in the ordinary run
   screen.

<a href="screenshots/android/07-shared-text.png"><img src="screenshots/android/07-shared-text.png" width="225" alt="Choosing a flow for a shared note on Android"></a>

To ask about a page, share one HTTP or HTTPS address to **Browse and
summarize**. Check **Page URL**, the browser name and its E2LLM connection,
then start the flow. If an app sends more than the address, paste the URL
into the field yourself. [Set up a connected browser](INSTALL-ANDROID.md#browser-workflows)

## Use a note as text

In 2.6.0 open **Summarize text → Open a .txt file** or share one
plain text file from a file manager. When the chooser offers two ways
to use a file, choose **Use as text** to read it into an editable field.
**Use as an attachment** keeps the original bytes for a flow that accepts
files. A tool that lists attachments sees their metadata.

Try a note containing two sentences. The file must have a `.txt` name,
a `text/plain` media type and nonblank UTF-8 text. The provider may
contact a storage service. Read the preview, then tap **Use as text**.
The text replaces one field in a matching draft. Other fields and
attachments stay with that draft. Opening another flow replaces the
draft. Cancel to keep what you had. No model or tool runs until you start.

The setup must have one unambiguous `as: text` receiver accepting
`text/plain`. Its `maxBytes` applies to the original bytes, including
any UTF-8 byte order mark. **Summarize text** allows 8,192 bytes. A
structured text field also keeps its existing character limit. The reader
checks one stream through its end, reads at most one byte beyond the limit
and drops an initial byte order mark. A size mismatch, invalid UTF-8,
binary control characters, lost permission or a read taking over 30 seconds
leaves the field alone. Reopen the picker to try again.

A file provider can keep working after you cancel. The picker and share
sheet allow up to two outstanding file checks or note reads between
them. If both are still busy, the next file fails promptly. You can
paste text immediately or try the file again once a provider finishes.
A late response cannot replace your draft.

This path treats the note as text. It does not parse document structure,
follow links, select fields or open a web address. The app requests no
persistent file permission. Once accepted, text follows the same
[storage and connection rules](ANDROID-DATA.md) as anything you type.

## Try sharing a file

The **Inspect shared files** example shows a file’s MIME type, byte count
and SHA-256 entirely on your device. It needs no model download. Open the
bundle’s repository file page, use its download button, then choose
**Manage flows → Import flow file** on your phone.
[Get the file inspector bundle](../examples/shared-file-inspection.tar)

From your file manager, share a photo or a PDF to **Inspect shared files**.
Check the size in the draft and tap **Start run**. At the end, tap **View
file-inventory** to read the JSON or **Share file-inventory** to send it
to a destination you choose.
The example accepts up to eight files, 8 MiB total. It checks headers for
familiar image, audio and PDF formats and treats other files as opaque bytes.

To rebuild the same bundle from source, run this command in a checkout.

```sh
python3 scripts/android/make_starter_bundles.py --attachment-example --output /tmp/shared-file-inspection.tar
```

[See the inventory on Android](screenshots/android/08-file-result.png) · [Read the file inspector source](../flows/diagnostics/shared-file-inspection/)

## Declare a flow's capabilities

Use `trollm.flow-setup.v2` in the root's pinned setup descriptor.
The optional `sharing` object uses version 1. Existing v1 descriptors still
load on newer builds. Earlier APKs refuse a v2 descriptor at bundle import.
If you need to support those APKs, keep the original v1 bundle available
as a separate revision. The bundled text and browser starters use v2 in this
build and retain the prior installed revision on upgrade.
[Setup schema](../schemas/flow-setup.v2.schema.json)

```json
{
  "version": 1,
  "receive": [
    {
      "mimeTypes": ["text/plain", "text/uri-list"],
      "as": "url",
      "input": "url",
      "maxItems": 1,
      "maxBytes": 8192
    }
  ],
  "send": [{"source": "report", "mimeType": "text/plain"}]
}
```

A receive mapping names one input and declares a byte limit for the whole share.
A `text` mapping uses `text/plain` and targets a text field or `$text`
for the legacy single text input. A `url` mapping targets a declared URL field
and accepts one address. Use `text/uri-list` for an address on its own line.
MIME ranges for the same transport representation must be disjoint. The app can offer several
different installed flows for a share that fits more than one declaration.

An `attachment` mapping targets a declared `kind: attachment` field. A
direct `local.inspect_attachments` task binds that field as `reference`, fixes
`inputKey` to the field name and fixes `exportOriginal` to a boolean.
Android stages streams after you select a flow. **Start run** verifies the
staged receipt and adopts the bytes into that run. A cold **Resume saved run**
uses those copies after the sender's grant ends. Preparing or reopening a
draft does not start the worker. The next explicit run entry collects eligible
private drafts that no screen or pending start owns.
[Example flow](../flows/diagnostics/shared-file-inspection/)

A report share requires a task that produces a report on a successful exit.
An artifact share names a complete recorded JSON output whose latest write
passed verification in the same producing task attempt. A flow accepting one
attachment can additionally name `shared-original` when its direct inspector
fixes `exportOriginal: true`. For that output, use the single declared MIME
or `application/octet-stream`. The chosen recipient receives an Android
read-only URI scoped to the recorded result. The URI does not expose internal
run directories or other artifacts.

## Temporary diagnostic shares and saved files

**Share** creates an app-private diagnostic copy with one hour for new reads
on the current device boot. Android also controls how long its recipient grant
lasts. A recipient that already opened the file can finish reading it. The next
explicit Start, Resume or frozen replay Start collects expired copies and
abandoned incoming drafts while preserving the draft being admitted.
**Save** writes a durable file to the location you choose. It stays available
under that location's own retention policy. Pre-upgrade diagnostic links stay
under the original Android grant so a new app version cannot prematurely
expire a recipient's access.

## Prepare one flow for an operator

Use single-flow mode when you want to hand someone a phone for one job.

1. Prepare that flow's models and any connections the operator will need.
   Make sure Android has a screen lock. From the library, choose
   **Manage flows → Single-flow mode** and select the installed bundle revision.
2. Choose whether the operator may receive shared input or share a
   declared result. In 2.4, **Allow this flow’s configured remote tools** is
   off by default when a flow or subflow declares a remote server. It can
   stay off for that installed flow. Local steps can run. If a later step
   needs a remote tool, the saved attempt stops with the remote-tools-off
   reason before contacting the server. Enabling permission lets the flow
   use its authored grants and configured connections. In 2.3, a flow
   declaring a remote server required remote permission to enter single-flow
   mode.
3. When the worker finishes, **Start another** opens a fresh session. To
   return to the library and retained history, choose **Owner exit** and
   confirm the device screen lock.

If the app reopens, it can return to the saved run after verifying its bundle
and receipt. Resume still takes a tap and keeps the permission for that saved
attempt. The owner can approve a different permission for a new session after
Owner exit. An unavailable revision or unconfirmed Start requires owner
attention. Editing, personal workspace pairing, About and detailed recordings
remain in the owner library. Android continues to control Home, Settings and
the system share sheet.

For personal flows, the library's active revision receives incoming shared
text. Installing or retrieving a later revision leaves the current choice
in place until you choose **Make active**. Earlier results and the selected
single-flow installation keep their exact revision.
[Edit and select a revision](FLOW-EDITOR.md) · [Send to phone](PERSONAL-PAIRING.md)

## Saving tool evidence on Android

An ordinary installed flow with tool tasks offers **Save tool calls and
results** before Start. That includes bundled and imported flows whose
verified task registry grants tools. Each fresh run starts with recording
off. The person starting the run decides whether to keep original tool
arguments and results on this device for replay. The extra run details setting
independently controls diagnostic capture. An explicit Resume continues an
existing run with its original recording choice. Single-flow operator sessions
and managed source runs use their existing retention settings.

After a run has closed, open **Review tool recording** from its ordinary
run screen. The dialog shows the file count, size and journal SHA-256.
In 2.3.0 this was the complete review dialog. In 2.4 the owner can also
inspect individual retained tool calls.

1. Use **Previous** and **Next** to browse 12 calls per page, up to 4,096
   review rows. Additional call records are identified as omitted from
   the preview.
2. Tap **Reveal arguments and result** beside a call. Inspect the actual
   effective arguments and gateway result. To inspect a saved result
   file, choose **Reveal saved result artifact**. Each text preview is
   limited to 8 KiB of valid UTF-8, with an explicit indication of
   truncation, empty data, binary material or omitted evidence.
3. **Hide call details** returns you to the call list. Choose **Save ZIP**
   and a private local document location when you have reviewed the
   recording. Keep the displayed journal SHA-256 separately from the ZIP
   for later verification.

Reviewing or saving a completed recording to a local destination works
with radios off and retained files already on the phone. The app keeps
revealed data in the current review screen, outside saved UI state,
diagnostic events and telemetry. The complete ZIP can still contain
private arguments, results and artifacts, including text beyond preview
limits and binary material. If you copy preview text, Android controls
its clipboard. The document picker requests a local destination. Check
the full archive before sharing, and consider who can read or synchronize
the chosen location.

The native verifier checks the pinned journal and evidence during review.
Saving compares the reviewed entry list against the source again, writes
a temporary ZIP in app-private storage, verifies each streamed member and
rechecks every referenced entry before copying the ZIP to your selected
document. Cancellation or an integrity failure discards the staged ZIP.
If the recording changes or the app loses its review while the picker is
open, review again before saving. A destination provider may retain an
incomplete document after a failed copy or cancellation. Check the
destination and remove any incomplete copy before retrying.

Single-flow mode keeps this review and raw recording export outside the
operator screen. Use **Owner exit** and the device screen lock to return
to ordinary history. For workstation replay, use the journal SHA-256 you
kept from the trusted original review. [Recorded tool replay](RECORDED-TOOL-REPLAY.md)

## Device acceptance

Use one installed candidate and note its exact APK and flow identities.
Check cold and warm Sharesheet entry with an editable text passage, a browser
URL, a nonmatching type and two matching flows. Rotate during intake and
during Start. Cancel the chooser and repeat the same share. Confirm that just
opening a shared draft records no worker or tool call. Complete the text flow
and choose a recipient for its report.

Exercise ClipData and stream extras with overlapping items, one mixed file
share, a mismatched header, a revoked grant, a truncated stream and a stream
over the flow limit. Leave a draft, start a new run and confirm its eligible
scratch is reclaimed. Stop the app after a shared file has been adopted,
reopen and explicitly resume. Confirm the inventory references the original
digests. Share the permitted artifact and check that the receiving app can
still read it after a later start.

Enable single-flow mode while idle and confirm an active run blocks entry.
Check Back, notifications, an incoming share with sharing disabled, repeated
share delivery during a session, process restart and a missing bundle.
Start a fresh session, then confirm the previous input and result are hidden.
Check owner exit with a missing model or unreachable configured service.
In 2.4, leave remote permission off for a mixed flow. Exercise an entirely
local route and a route that reaches a remote tool. Verify that the former
can finish and the latter stops with its saved step and permission reason.
Check that the server, credential source and cached tool data were untouched
on the denied route, including after interrupted Resume. Test enabled remote
permission and ordinary owner runs separately.
