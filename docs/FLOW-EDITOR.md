# Turn a summary into meeting action items

In trollm 2.6.0, you can copy **Summarize text**, change its
instructions, choose a local model and try the copy on the same phone.
Open the library and choose **Manage flows → Create from example**. The
embedded editor works offline from its first opening. An absent model
still needs a verified download before it can run.

The browser editor also works from a trusted installation. To run your own,
[start the Linux container](../apps/flow-review/deploy/README.md#start-the-viewer-with-docker)
and open `http://127.0.0.1:8080` on that computer. On a phone, use the
address of an installation reachable from the phone. The default loopback
address on a phone points to the phone itself.

Browser **Edit**, local **Review** and **Traces** work without a sign-in or
workspace. You can download a compatible `.tar` bundle and transfer it to
Android or Linux as a file. The optional personal workspace connection
supports publishing a revision and reviewing it on a paired phone.

## Choose a language

On Android the editor follows **Settings → Language**. In a browser,
open the globe menu to choose one of 29 languages. This changes the
controls and help around your draft. The prompt, sample note and model
answer stay in their original language. Try a short example to check how
well your chosen model handles the language you want to use.

The screenshots below show an earlier layout. The steps work with the
current editor.

## Make a copy

1. In the phone's flow editor or browser **Edit** page, choose **Make a copy**.
   Name it **Meeting action items**. Set
   **Description** to “List decisions, owners and deadlines from a meeting.”
   Set **Input label** to “Meeting note” and the placeholder to “Paste notes”.
2. In **Instructions**, replace the wording above **User input** with the
   text below. Leave a blank line at the end so the note begins on its own
   line. The input stays in place when you edit either side.
3. Enter the example in **Sample input**. Check the preview. This shows
   what the task template contributes before model-specific formatting.
   The app runs the model when you choose **Start run**.
4. In **Model**, keep Qwen for a smaller first download or select Gemma to
   try a different model. Check the download size. Under **Advanced settings**
   you can change context, sampling, output length and time limits. Leave
   room in the context for the note as well as the answer.
5. In the Android editor, choose **Try on this phone**. The browser editor
   offers **Download bundle** instead. The phone can also **Save bundle…**
   to keep a portable file. Each bundle contains the prompt, model reference,
   input settings and execution files.

Suggested instructions

> List each action, its owner and due date. If the note leaves a detail out,
> write “unspecified”. Use only the supplied note.

Sample input

> Maya will send the slides by Friday. Ben will book a room.

![Editing a meeting prompt and previewing the sample note](screenshots/flow-editor.png)

[See the same editor at phone width](screenshots/flow-editor-phone.png)

## Try it on the device

**Try on this phone** opens a native **Review revision** dialog. Compare the
instructions, input settings and model pin. Check the download size and
permissions. **Install and open setup** installs the exact reviewed content
and opens normal preparation for that revision. If the review fails, return to
the draft and try again or choose **Save bundle…** to keep your work.

<p>
  <a href="screenshots/android/10-on-device-editor.png"><img src="screenshots/android/10-on-device-editor.png" width="185" alt="Choose Make a copy for Summarize text in the Android editor"></a>
  <a href="screenshots/android/11-review-revision.png"><img src="screenshots/android/11-review-revision.png" width="185" alt="Check the model download, permissions and input for Meeting action items before installing"></a>
</p>

These screens show a first copy in the Android 2.4 editor on an emulator.
Scroll down in **Review revision** to check both sides of the input.
**Back to draft** lets you keep editing without installing anything.
When you change an installed copy, check which revision the comparison
uses. Older runs still open the revision they used.

A revision you installed earlier can have saved model overrides. Setup
shows the effective model and settings before preparing it. Check the
differences and choose **Use saved model settings** to keep your changes
or **Restore defaults** to use the reviewed bundle's settings. Neither
choice starts the run for you.

For a downloaded bundle, open **Manage flows → Import flow file → Choose file**
on Android, or **Import flow** on Linux. Review the source and requested
capabilities. The manifest hashes establish the integrity of the files.
Android 2.3 supports imported compatible personal flows and revision choices.
Android 2.4 adds the native editor and review handoff.

Enter the sample meeting note in the native setup form and choose **Start run**
after model verification. Look for Maya's deadline of Friday and an unspecified
deadline for Ben. Run it again after replacing “by Friday” with “next week”.
Check whether the answer follows the change. A completed flow can still
contain model errors.

To compare timings, choose **Measurements only** on Android or **Record a
Perfetto trace** on Linux before starting. On Android, open the stopped run
in **Run history** and choose **View timeline** or **View in Perfetto**. Use
**Save Perfetto trace…** to keep the full trace. In the browser editor, use
**Traces → Open trace file…** to inspect an exported file. Keep the same note
and generation limits when comparing models. [Read a timeline](PERFETTO.md)

## Return to a draft or an earlier revision

- **All drafts** lists work saved on this device. The Android editor keeps its
  own app-private drafts, separate from browser site storage. Wait for
  **Saved on this device** before leaving. If the editor closes or the phone
  restarts, reopen Create from example and select a saved draft. Keep a saved
  bundle for anything you want to retain if draft storage is unavailable.
- In the browser, **Open bundle…** reopens a personal copy from a file. On
  Android, select **Edit this revision** in an installed revision's library
  dialog or from its stopped saved result. The editor opens that exact parent.
  Earlier answers remain accessible from History. **Make another copy** starts
  an independent flow. The first export of a new copy is version 1. An edit
  against an installed revision produces a new version. Re-exporting the same
  document unchanged keeps the same installation identity.
- The first installation becomes active. Installing another revision keeps
  the current choice. On Android choose **Make active** under **Revisions** in
  the library, or **Make this revision active** after a file import. On Linux
  open **Installed revisions**. Open any retained revision for a trial before
  changing the default. The active revision is the library default and the
  one offered for normal Android sharing. Single-flow mode and History keep
  their selected installation. Resume uses the saved revision.
- Two independent edits can both be version 2. Compare their short revision
  identifiers and full installation digests. The archive digest identifies the
  transferred tar bytes. The installation digest is the SHA-256 of the manifest.
  The root flow digest addresses the installed library entry. The root plan
  includes a comment with the dependency inventory digest so a prompt-only
  edit changes its root identity.
- If a project index needs recovery, Android shows any recoverable revisions
  in **Personal revision recovery**. Save those exact bundles for later use.
  Healthy flows and retained history remain available.

## Send a personal revision to your phone

On a configured HTTPS personal workspace, open **Try it → Send to phone** in
the browser editor. Enter the owner key, choose **Review project** and
**Publish revision**, then **Create invitation → Copy invitation**. On the
phone, open **Manage flows → Send to phone** and review the copied invitation.
Check the service and certificate identity before approving. You can select
and review a published revision, install it and open setup without a file picker.
The workspace owner can manage existing device grants from **Paired phones**
on the editor home. Disconnecting removes the phone's local authorization and
requests revocation. Installed flows remain usable offline.
[Pair and retrieve a personal revision](PERSONAL-PAIRING.md)

## What can I change?

A compatible package has one model task, one text input, a successful
end, one prose result, one model slot and no tools or connections. Use
the existing `{{ user_input }}` binding exactly once. The editor protects
it and updates the registry-linked prompt. Extra template expressions,
routing, verification, shared files, recovery, structured inputs, custom
asset sources and tool permissions need [source authoring](FLOW-AUTHORING.md).
Model choices come from the [pinned catalogue](../crates/trollm-flow/src/models.json).
The starter's plain-text receive and report-sharing capabilities carry over.

For a larger flow, open **Review** on a wide screen. Inspect the graph,
attach feedback to the relevant task or file and compare the next
revision. Browser review checks structure, references and file hashes
where a manifest is supplied. Native installation checks setup, engines
and execution contracts again. The self-hosted reviewer can also check
output schemas and browse mapped packages. [Review and compare](../apps/flow-review/README.md#review-loop)

## Where the data goes

| Action | Data handling |
| --- | --- |
| Edit or review local files | The embedded or browser editor runs the shared Rust code in a Web Worker. Keep editor bundles and source selections within 2 MiB. Android independently verifies the candidate in its native reader. |
| Save a draft | The Android app or browser stores the project in its own IndexedDB. Sample input stays in the open editor and is excluded from drafts and bundles. |
| Write feedback in browser Review | From 2.6.0, builds with **Delete all review notes** save comments, unfinished text and targets in separate local storage. Reopen the same files in the same review mode. [Recover or delete notes](../apps/flow-review/README.md#recover-or-delete-review-notes). In 2.5.2, export comments before closing. |
| Open a trace | Android loads its packaged Perfetto UI on demand and streams the selected recording. The browser loads its pinned viewer on demand and passes the selected file. Both keep traces out of drafts and recent-trace caches. |
| Use a self-hosted catalogue | Files you explicitly open for server inspection go to that host. This option needs the review server. Choose a trusted installation. |
| Publish and pull | An explicitly selected bundle goes to the owner's HTTPS personal workspace. The phone retrieves the selected publication using a scoped authorization, rechecks identities and installs after review. |
| Import and run | Android or Linux verifies the bundle and the model. Downloads contact the model host. Starting a flow is a separate action. |

The Android APK includes its editor and full viewer. Opening either is an
explicit action, and the host blocks external requests. A device with an
unsupported WebView or insufficient memory can still import a compatible
bundle and save its original trace for a desktop.

After the first successful load on HTTPS or loopback, a supported browser
can cache the editor for offline use. Load the browser trace viewer while
connected before trying it offline. Clearing site data can remove cached
assets, drafts and review notes. With no writable storage, save a bundle,
export added comments and copy unfinished text before leaving.
If the browser cannot start WebAssembly, keep the starter download and try
a different browser or the [source exercise](FLOW-AUTHORING.md#make-one-small-change-to-an-existing-starter).
