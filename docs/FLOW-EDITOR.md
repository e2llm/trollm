# Turn a summary into meeting action items

With the 2.3.0 Flow Editor you can copy **Summarize text**, change its
instructions and select a local model from a browser. The download is a
normal trollm flow. You can edit on the same phone that runs the flow.

Use a trusted installation of Flow Editor. To run your own,
[start the Linux container](../apps/flow-review/deploy/README.md#start-the-viewer-with-docker)
and open `http://127.0.0.1:8080` on that computer. On a phone, use the
address of an installation reachable from the phone. The default loopback
address on a phone points to the phone itself.

You can also download the bundle on your computer and transfer it to
your phone as a file. **Edit**, local **Review** and **Traces** work
without a sign-in, QR code or workspace.

## Make a copy

1. Choose **Edit → Make a copy**. Name it **Meeting action items**. Set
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
5. Choose **Download bundle** and keep the `.tar` intact. The browser packages
   the prompt, model reference, input settings and execution files. The app
   can reuse an existing verified model or download and check it on demand.

Suggested instructions

> List each action, its owner and due date. If the note leaves a detail out,
> write “unspecified”. Use only the supplied note.

Sample input

> Maya will send the slides by Friday. Ben will book a room.

![Editing a meeting prompt and previewing the sample note](screenshots/flow-editor.png)

[See the same editor at phone width](screenshots/flow-editor-phone.png)

## Try it on the device

On Android, open **Manage flows → Import flow file → Choose file** and select
the download. On Linux, open **Import flow**. Review the model on the
preparation screen. A matching file checksum establishes integrity relative
to the manifest. Choose a source you trust.

Run the example. Look for Maya’s deadline of Friday and an unspecified
deadline for Ben. Run it again after replacing “by Friday” with “next week”.
Check whether the answer follows the change. The model can invent facts even
when the flow finishes successfully.

To compare timings, choose **Measurements only** on Android or **Record a
Perfetto trace** on Linux before starting. On Android, open the stopped run
in **Run history → View timeline**. Export a `.pftrace` and choose **Traces →
Open trace file…** in the editor for the detailed view. Keep the same note
and generation limits when comparing models. [Read a timeline](PERFETTO.md)

## Return to a draft or an earlier revision

- **All drafts** lists work saved in this browser at this site. Wait for
  **Saved on this device** before closing the tab. Storage can be cleared
  or evicted. Keep a downloaded bundle for anything you want to retain.
- **Open bundle…** reopens a personal copy from a file. The first export
  of a new copy is version 1. Editing an exported copy and downloading it
  again advances its version. Downloading it unchanged gives identical bytes.
  **Make another copy** starts an independent flow.
- The first installation becomes active. Installing another revision keeps
  the current choice. On Android use **Make this revision active** after
  import or open **Revisions** on the library entry. On Linux open
  **Installed revisions**. You can open a revision for a trial before
  making it active. The active revision is the library default and the
  one offered for normal Android sharing. Single-flow mode keeps its
  selected installation. History and Resume keep their exact original files.
- Two independent edits can both be version 2. Compare the short revision
  identifiers on the device. The full installation digest is the SHA-256 of
  the manifest. The copy's root plan also carries a comment with the digest
  of the dependency inventory. This makes a prompt-only change visible to
  existing installers that address the root file by its bytes.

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
| Edit or review local files | The browser runs the shared Rust code in a Web Worker. Keep bundles and source selections within 2 MiB for browser editing and review. |
| Save a draft | The browser stores the project in IndexedDB. Sample input stays in the open tab and is excluded from drafts and downloads. |
| Open a trace | The browser loads a pinned Perfetto UI on demand and passes the chosen file to it. The editor leaves traces out of drafts and site caches. |
| Use a self-hosted catalogue | Files you explicitly open for server inspection go to that host. This option needs the review server. Choose a trusted installation. |
| Import and run | Android or Linux verifies the bundle and the model. Downloads contact the model host. Starting a flow is a separate action. |

After the first successful load on HTTPS or loopback, a supported browser
can cache the editor for offline use. Load the trace viewer while connected
before trying it offline. Clearing site data can remove cached assets and
drafts. With no writable storage, download a copy before leaving. If the
browser cannot start WebAssembly, keep the starter download and try a
different browser or the [source exercise](FLOW-AUTHORING.md#make-one-small-change-to-an-existing-starter).
