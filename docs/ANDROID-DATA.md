# Your data on Android

For a first run with a private note, choose **Summarize text**. Download its
model, then try the note offline. **Check a total** works the same way once
both its models are ready. To check the app’s data choices while you’re away
from this guide, open **Flow library → Manage flows → Your data**.

| When you… | What happens to the data |
| --- | --- |
| Start a flow | The app keeps the input, progress, tool evidence used by the flow, and result in its private storage so you can reopen or resume the run. A file you share into a flow is copied for that run. Review the input and flow before tapping **Start**. |
| Download a model | Android contacts the model host you chose. The app verifies the file against the expected SHA-256 and keeps it locally for later runs. |
| Use a connected flow | The configured service receives its tool requests. Browser flows may involve an account and a browser on another device. Review the flow's connections and tool grants. Remote services manage their own copies and session lifetimes. |
| Import an editor copy in 2.3.0 | The app retains the immutable files for installed revisions and the active choice locally. The browser stores its own drafts. Removing browser data does not remove installed flows. [Manage a copy](FLOW-EDITOR.md) |
| Save a Perfetto trace in 2.2.0 or later | The file includes authored step and tool names, timing, outcomes, identifiers, model digests and available device readings. You choose where to save it. Prompt text, replies and tool payloads have separate controls. [Inspect a trace](PERFETTO.md) |
| Turn on extra run details | Measurements can include the OS build fingerprint, hardware model, timing, memory and available sensor readings. The text option also retains model inputs and replies. **Save tool calls and results** separately retains original arguments and responses that can include private records. These options start off for a fresh run. |
| Copy, save or share | **Copy** uses the Android clipboard. **Save** writes to the document location you select. **Share** grants access to the recipient you choose. Review the exact contents before sharing, because automatic credential filtering can miss unfamiliar formats. |

Choose **Save file** when you need a copy you can reopen later. A temporary
diagnostic share allows new reads for up to an hour on the same boot, subject
to Android’s recipient grant. A later explicit run cleans up expired scratch.
A saved file stays in the location you chose, and recipients control any
copies they keep.

Before using Android’s **Clear storage** or uninstalling the app, export
anything you want to keep. Clearing storage removes that app’s local history,
connections and downloaded models. [Sharing and temporary files](ANDROID-FLOW-SHARING.md#temporary-diagnostic-shares-and-saved-files) · [Capture and export](../apps/android/README.md#run-evidence-on-android)
