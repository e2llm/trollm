# Summary-30 on Android

Measure how six local model configurations run on your phone. Summary-30 v1
uses 30 fixed English notices, with 180 model calls in a fixed order. A
benchmark produces measured outcomes and timings. Quality judgments require a
separate review of what each model wrote.

## Prepare the benchmark

In 2.5.2 you can choose **Check contribution access** before downloading
any models. Skip that step to run and compare on your phone without an
account. [Contributing to Bench](#contribute-to-bench) is optional.

1. Choose **Benchmark this phone** in the library. The Summary-30 benchmark
   screen lists the six configurations, missing download bytes, available
   storage and required workspace. The six weight files total 7.35 GB. The app
   reuses verified files held in its shared model store.
2. Choose **Download missing models**. The default download policy uses Wi-Fi
   or another unmetered connection. You can allow metered data. Roaming stays
   blocked. Once preparation finishes, you can disconnect from the network.
3. Choose **Check six configurations** for an optional compatibility check. It
   makes one short unscored call per configuration. These six separate calls
   verify that the models can complete a local generation on your phone. The
   results show completed, failed, timed-out or interrupted checks. The full
   180-call campaign has its own recorded attempts.
4. Select a per-call deadline of 60 or 300 seconds. The total call allowance is
   three or fifteen hours, including model verification, loading and
   inference. Recharging, cooling and recovery may extend the total campaign
   duration. You can enable progress notifications separately.

The full benchmark requires a 64-bit Android process with both local engines.
The ordinary app includes the BitNet engine on arm64-v8a and x86_64. After the
six weight downloads, the benchmark runs locally without an account, computer
or ADB connection.

## Run, pause and resume

Start on battery power above 20%. The app pauses when it observes external
power, 20% charge or less, moderate or higher Android thermal status, battery
temperature of 45°C or higher, low memory, or unavailable safety readings.
It checks conditions before, during and after calls. Pause and deadlines
request a stop. The model can take longer to return, including while it
loads or releases a file. Wait until the worker stops and the controls
become available. Cool or recharge the phone, disconnect external power
and resume explicitly.

Finish the campaign before updating the app if you need one continuous
result. You can still view and export earlier measurements after updating.
Start a new campaign to measure a new app build. This keeps measurements
from different builds separate.

Each attempt is saved before a native call starts, then its outcome is saved
before the next cell begins. The campaign shows finished cells, missing cells,
completed calls, failures, timeouts, blocked attempts and interrupted attempts.
Completed, failed and timed-out cells stay in place. Resume retries the next
cell after a blocked or interrupted attempt. After an app restart, a lost
in-flight attempt is recovered as interrupted and awaits your explicit resume.
A failed model call and an unexpected worker stop have separate messages.
If the app cannot save the latest result, free some storage and choose
**Save result again** before closing the app. That last result can be lost
if Android ends the process first. Save a measurements file as a separate
copy if needed.

Android may stop the benchmark after the app's background data-sync service
has used six hours of its allowance on Android 15 and later. When that happens,
return to the app to resume. Bringing it into the foreground renews the system
allowance. [Android foreground-service timeouts](https://developer.android.com/develop/background-work/services/fgs/timeout)

## Save measurements and manage space

After pausing or completing the campaign, choose **Save measurements file**.
Use the Android document picker to save the file on your phone. It contains
the benchmark identifiers, campaign ID, app build, deadline, Android API,
CPU architecture, approximate RAM, attempt outcomes and numeric measurements.
New campaigns in 2.5.2 also include the phone manufacturer and model and the
chip manufacturer and model wherever Android reports them. Unavailable values
stay unknown. The combination can be recognizable. Prompts, replies, text
hashes, serial numbers, Android IDs and firmware fingerprints stay out of
the file. The app keeps any local replies separately.

In 2.5.2, use **Compare or contribute → Compare on this phone** with two or
more saved campaigns. The app totals elapsed time over the calls that
completed with a timing in both campaigns. Check the number of matches,
failures and timeouts before interpreting those totals.

Open [Compare runs in Camp](https://camp.trollm.im/measurements/) on the
phone. Load a reference while online or use two saved phone files. After
loading a reference you can disconnect, select your measurements and
save the comparison offline. Your file stays in the browser. A lab
reference uses a different measurement method. Check the deadline and
method before comparing results. To inspect published lab answers
and their ratings, use [Bench](https://bench.trollm.im/).

You can retain independent campaigns for different deadlines or repeated runs.
A resumed campaign keeps its original app build, device descriptors and deadline.
Begin a new campaign if those change. Each campaign can retain 1,800 attempts,
and the app can hold up to 20 campaigns. Save a measurements file before deleting
an older local campaign and its replies.

The storage view counts campaigns and local replies separately from verified
model files. Those model files can be shared with other work. Choose **Check
storage again** after freeing space outside the app.

Use **Remove unused benchmark downloads** to recover model space. The app
shows which verified files were downloaded for this benchmark alone and can
be removed. It retains models linked to other flows, runs, replays or shared
files. Saved editor data and unresolved reference information can prevent an
eligibility check. In that case the app retains the affected weights. Removing
an unused model requires confirmation and it can be downloaded again later.

For downloads from 2.5.0, the app first checks its benchmark-only receipt
against the original path, size and modification time, verifies the pinned
SHA-256 again and checks that the file identity stayed the same throughout.
That older receipt cannot distinguish a copy already substituted with identical
bytes and metadata. If any check fails or verification is interrupted, the
app keeps the file. A later checksum match alone cannot make it removable.

Cancelling preparation stops future transfers in its batch and any incomplete
transfer the batch owns.

## Contribute to Bench

Direct sending in 2.5.2 requires a supported release build, a verified
Android return link and a compatible Camp service. If Android cannot verify
the link, [try these sign-in steps](INSTALL-ANDROID.md#camp-sign-in-stops-before-the-browser-opens).
Keep the saved campaign on your phone.

To compare in a browser, choose **Save measurements file**. Open
[Compare runs in Camp](https://camp.trollm.im/measurements/) and choose
that file. Comparing a file locally leaves the decision to send it to you.

1. Choose **Check contribution access** or open a paused or completed
   campaign and choose **Compare or contribute**. Check the recorded phone,
   chip, call counts and deadline. Expand **Review exact measurements (JSON)**
   to read the document. Choose **Keep local** to leave it on the phone.
2. Sign in with your browser. Check the account shown on return. Choose
   **Request or manage access in Camp** if you need an invitation. You can
   check or cancel a pending request there. Return and sign in again after
   a grant or to change the account. Signing in sends no measurements.
   Choosing **Keep local** while waiting cancels that sign-in. A late
   browser return cannot reopen it. If you see a storage warning, free
   space before starting a fresh sign-in. Earlier receipts are separate.
3. Review the selected campaign and destination account. **Send privately**
   sends that document to Camp. If the app closes or you lose the
   connection, reopen the campaign, sign in to the original account and
   choose **Check receipt**. This checks the original transfer without
   sending the measurements again. Retry explicitly only after Camp
   confirms it has no matching receipt.
4. Choose **Review or withdraw in Camp**. Match the receipt, check the
   exact public preview and decide whether to approve it. A separate
   reviewer must also approve publication. An extended campaign needs
   fresh approval. Check status or withdraw through Camp even after your
   contribution access expires. Deleting the local campaign leaves a
   submission in Camp.

Camp retains private measurements for up to seven days. Retrying the same
document does not extend that period. Published phone results are
self-reported and separate from scored lab results. Withdrawal cannot
recall copies others saved. [Android data choices](ANDROID-DATA.md) ·
[Measurements policy](https://trollm.im/privacy/#measurements)

## The measurement profile

The phone profile is `android-phone-v1`, derived from the
[published Summary-30 v1 kit](https://huggingface.co/spaces/Alechko375/TroLLM-Edge-AI-Benchmark/blob/5ed6aa0ff6bb7c1200af6cc47ce62422b782d947/index.html).
It preserves the kit's exact model files, 30 inputs, summary prompt and 180-cell
order. The [pinned profile](../crates/trollm-uniffi/src/summary_benchmark/profile.json)
contains all six model checksums, immutable download URLs and workload settings.

| Configuration | Engine | Weight size (bytes) |
| --- | --- | ---: |
| Microsoft BitNet b1.58 2B4T I2_S | BitNet CPU | 1,187,801,280 |
| Qwen3.5 2B Q4_0 | llama.cpp | 1,214,873,856 |
| Qwen3.5 2B Q3_K_M | llama.cpp | 1,107,149,056 |
| Qwen3.5 2B Q4_K_M | llama.cpp | 1,280,835,840 |
| Granite 3.3 2B Instruct IQ3_M | llama.cpp | 1,169,290,816 |
| Gemma 2 2B IT IQ3_M | llama.cpp | 1,393,561,440 |

Each measured call verifies and loads its model and creates a fresh context.
The context and total budget are 4096 tokens, with an output cap of 2048,
temperature 0.2, top-p 0.95, four compute threads, four batch threads, a
2048-token batch and a 512-token micro-batch. The adapters use their native
chat templates and random sampler seed. The app process and OS file cache may
stay warm between calls. The lab kit uses cold app processes, so these profile
identities remain distinct pending paired measurements.

The [v2 schema](../schemas/summary-measurements.v2.schema.json) defines
exports for new campaigns in 2.5.2. The app captures Android's manufacturer,
model and chip fields when creating the campaign. Both the saved file and
the direct transfer use the same document. Existing 2.5.0 campaigns keep
their [v1 format](../schemas/summary-measurements.v1.schema.json) and their
original build. The app never fills missing hardware fields from a phone
opening an older result.

Elapsed time covers native model verification, load,
generation and release. First sampled token time is relative to generation
entry. The peak PSS field is the largest observed process memory sample in the
attempt. Battery percent and Android thermal status are measured at attempt
boundaries. Missing measurements are null. A completed call has an observed
native outcome. Its elapsed time or token count cannot judge factual accuracy.
