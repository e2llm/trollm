# Your data on Android

For a first run with a private note, choose **Summarize text**. Download its
model, then try the note offline. **Check a total** works the same way once
both its models are ready. To check the app’s data choices while you’re away
from this guide, open **Flow library → Settings → Your data** in 2.5.2 or later.
In 2.5.0 use **Manage flows → Your data**.

| When you… | What happens to the data |
| --- | --- |
| Open a text note | The file provider may contact its storage service. You review the text on your phone. Only the text you accept and leave in the field becomes input when you start. The app does not keep permission to reopen the original file. |
| Check connected tools | The app contacts the selected server using the configured identity, including any sign-in refresh. It reads tool definitions without sending the draft input or calling a tool. |
| Start a flow | The app keeps the input, progress, tool evidence used by the flow, and result in its private storage so you can reopen or resume the run. A file you share as an attachment is copied for that run. Review the input and flow before tapping **Start**. |
| Download a model | Android contacts the model host you chose. The app verifies the file against the expected SHA-256 and keeps it locally for later runs. |
| Use a connected flow | The configured service receives its tool requests. Browser flows may involve an account and a browser on another device. Review the flow's connections and tool grants. Remote services manage their own copies and session lifetimes. |
| Import an editor copy in 2.3.0 | The app retains the immutable files for installed revisions and the active choice locally. The browser stores its own drafts. Removing browser data does not remove installed flows. [Manage a copy](FLOW-EDITOR.md) |
| Save a Perfetto trace in 2.2.0 or later | The file includes authored step and tool names, timing, outcomes, identifiers, model digests and available device readings. You choose where to save it. Prompt text, replies and tool payloads have separate controls. [Inspect a trace](PERFETTO.md) |
| Turn on extra run details | Measurements can include the OS build fingerprint, hardware model, timing, memory and available sensor readings. The text option also retains model inputs and replies. **Save tool calls and results** separately retains original arguments and responses that can include private records. These options start off for a fresh run. |
| Review tool recording in 2.4 | For a closed recorded run, the owner can reveal individual retained arguments, gateway results and saved result artifacts. The local preview shows up to 8 KiB of text per item. Saving a ZIP includes the full verified recording, including private or binary content outside the preview. [Review and save](ANDROID-FLOW-SHARING.md#saving-tool-evidence-on-android) |
| Copy, save or share | **Copy** uses the Android clipboard. **Save** writes to the document location you select. **Share** grants access to the recipient you choose. Review the exact contents before sharing, because automatic credential filtering can miss unfamiliar formats. |

Choose **Save file** when you need a copy you can reopen later. A temporary
diagnostic share allows new reads for up to an hour on the same boot, subject
to Android’s recipient grant. A later explicit run cleans up expired scratch.
A saved file stays in the location you chose, and recipients control any
copies they keep.

## Report an answer

In 2.5.0, choose **Report this answer** next to a generated result.
Select the relevant passage, remove private details, pick a reason and
add a note if useful. Review the exact excerpt, reason, note, receipt
ID and recipient before choosing **Send report**. No account is required.
Discarding a draft sends nothing. If delivery is uncertain, retry the
same report explicitly. The app keeps the same receipt ID for that retry.

The report goes to insitu support over HTTPS. The app never automatically
attaches the prompt, full run, tool payloads, trace, model files or an
account. Review the excerpt carefully because a generated answer can
repeat private input. Save the receipt ID for a follow-up.
[Android privacy policy](https://trollm.im/privacy/#android)

## Compare a benchmark privately

[Summary-30](SUMMARY-BENCHMARK-ANDROID.md) runs locally after the six
model files have been prepared. Saving measurements creates a document
where you choose. It includes a random campaign ID, software build,
Android API, CPU architecture, approximate RAM, attempts and measurements.
From 2.5.2 new campaigns also record the phone manufacturer and model and the
chip manufacturer and model wherever Android reports them. Combinations
can be recognizable. Older campaigns keep their original fields. Both
formats omit serial numbers, Android IDs, build fingerprints, prompts,
replies, text hashes, traces and credentials.

From 2.5.2, **Compare or contribute** lets you compare two saved campaigns on
the phone. You can also open [Compare runs](https://camp.trollm.im/measurements/)
in Camp. Both comparisons work without an account. The browser can fetch the public timing reference without
sending your file. You can also compare two local files. A different
test method or time limit can change what the figures mean.

## Send measurements privately

From 2.5.2, **Check contribution access** opens the sign-in option before you
download any models. Sign-in uses the system browser and returns account
access to the app through a verified link. Checking access, comparing
campaigns and choosing a file in Camp leave the measurements local.

**Send privately** sends the reviewed measurements document to Camp for
the displayed account. The app saves the campaign selection, temporary
sign-in request and transfer record in encrypted app storage. Access tokens
stay in memory. If delivery is uncertain, **Check receipt** sends a digest
of the document to Camp under the same account. Review the
[steps to contribute](SUMMARY-BENCHMARK-ANDROID.md#contribute-to-bench)
and the [retention policy](https://trollm.im/privacy/#measurements).

Use Camp to review the exact public preview or withdraw a submission, even
after contribution access expires. Public release requires your approval of
that revision and a separate reviewer. Deleting a local campaign clears its
local transfer record and leaves the submission in Camp. Withdrawing from
[Bench](https://bench.trollm.im/) cannot recall copies others have saved.

## If background progress stops updating

In 2.3.0 the foreground service retried failed progress reads with increasing
delays of up to 30 seconds. In 2.4 an independent timer checks the time
since the last successful read, even if the current read is blocked.
A successful read or a new observation generation restarts the 90-second
window.

After about 90 seconds without a successful read, the app checks whether
the original native worker still owns the run. If needed, it requests a
cooperative pause at a safe boundary, or cancellation for a frozen replay
of saved prompts. It checks for confirmation for up to another 10 seconds.
It then releases that observer and its hardware sampler. Foreground state
and the wake lock stay with any remaining observers. A service timeout also
requests cooperative recovery for its workers. A frozen replay Start that
takes too long can remain unconfirmed while the app reconciles a late
native start.

If you see **Worker stop unconfirmed**, reopen the original run from history
and check its progress. The app refuses another Start while the worker
remains active or its stop is unconfirmed. A pause can take effect after
the observer has stopped, and a remote action may already have reached
its service. Review the saved evidence and the service's current state
where a write is uncertain.
Use **Cancel run** or **Resume saved run** when available. Resume explicitly
continues the original run under its saved recovery rules and a new
observation generation. A pending recovery request from the earlier
observer stays bound to that earlier worker generation.

After a process restart, saved progress remains available subject to the
original run's integrity checks. A run with unfinished saved progress
and a lost worker appears interrupted. Only an explicit **Resume saved run**
continues saved execution.

Before using Android’s **Clear storage** or uninstalling the app, export
anything you want to keep. Clearing storage removes that app’s local history,
connections and downloaded models. [Sharing and temporary files](ANDROID-FLOW-SHARING.md#temporary-diagnostic-shares-and-saved-files) · [Capture and export](../apps/android/README.md#run-evidence-on-android)
