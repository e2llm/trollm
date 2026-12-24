# Summary-30 on Android

Measure how six local model configurations run on your phone. Summary-30 v1
uses 30 fixed English notices, with 180 model calls in a fixed order. A
benchmark produces measured outcomes and timings. Quality judgments require a
separate review of what each model wrote.

## Prepare the benchmark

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
It checks conditions before, during and after calls. Native loading and
decoding stop at their cooperative boundaries, which may take a little time.
Cool or recharge the phone, disconnect external power and resume explicitly.

Each attempt is saved before a native call starts, then its outcome is saved
before the next cell begins. The campaign shows finished cells, missing cells,
completed calls, failures, timeouts, blocked attempts and interrupted attempts.
Completed, failed and timed-out cells stay in place. Resume retries the next
cell after a blocked or interrupted attempt. After an app restart, a lost
in-flight attempt is recovered as interrupted and awaits your explicit resume.

Android may stop the benchmark after the app's background data-sync service
has used six hours of its allowance on Android 15 and later. When that happens,
return to the app to resume. Bringing it into the foreground renews the system
allowance. [Android foreground-service timeouts](https://developer.android.com/develop/background-work/services/fgs/timeout)

## Save measurements and manage space

After pausing or completing the campaign, choose **Save measurements file**.
Use the Android document picker to save the file on your phone. It contains
only the benchmark identifiers, campaign ID, app build, deadline, coarse
hardware descriptors, attempt outcomes and numeric measurements. Local replies
are separate private files.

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

Use **Remove unused benchmark downloads** to recover model space. The app
shows which verified files were downloaded for this benchmark alone and can
be removed. It retains models linked to other flows, runs, replays or shared
files. Saved editor data and unresolved reference information can prevent an
eligibility check. In that case the app retains the affected weights. Removing
an unused model requires confirmation and it can be downloaded again later.
Cancelling preparation stops future transfers in its batch and any incomplete
transfer the batch owns.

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

The [measurements schema](../schemas/summary-measurements.v1.schema.json)
defines the export. Elapsed time covers native model verification, load,
generation and release. First sampled token time is relative to generation
entry. The peak PSS field is the largest observed process memory sample in the
attempt. Battery percent and Android thermal status are measured at attempt
boundaries. Missing measurements are null. A completed call has an observed
native outcome. Its elapsed time or token count cannot judge factual accuracy.
