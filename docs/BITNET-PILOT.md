# BitNet implementation and reference checks

For installation and a ready-to-import example, start with [Run BitNet on Android or Linux](BITNET.md).

A build with the `bitnet` feature can run the official Microsoft BitNet b1.58
2B4T I2_S GGUF in a tool-free prose slot. It can also load the ordinary coder
with its existing grammar. Both slots share one in-process llama.cpp library.
The setup descriptor and saved run configuration select the engine per model.
Omitted engines default to `llamaCpp`. The reasoner's output remains advisory.

The [example setup](../flows/examples/bitnet-reasoning.setup.json) pins the
1,187,801,280-byte Microsoft file at SHA-256
`4221b252fdd5fd25e15847adfeb5ee88886506ba50b8a34548374492884c2162`
and selects `"engine": "bitnet"`. Contexts from 1 to 4096 tokens are supported.
Android and the Linux desktop host check the engine before offering a transfer.
An Android build without the engine leaves any previously owned pilot files
and download receipts in place for a capable build. A
BitNet slot must serve tool-free model tasks. Bundle inspection checks the
authored routes and referenced children before a model transfer is offered.
The runtime checks the effective slot selection again at Start or Resume,
including host-provided overrides. Direct tool tasks and unused registry
entries do not invoke a model. The adapter also rejects a grammar at the
generation boundary. This source example has one
reasoner task, no tool grants and no remote connections.
[Plan](../flows/examples/bitnet-reasoning.flow.yaml) and
[task registry](../flows/tasks/bitnet-reasoning.tasks.yaml).

## Build and check

Host tests without weights cover the native grammar fixture and model policy.
Real generation requires the existing, checksum-pinned file. The mixed-slot
check also uses an instruction GGUF supplied in `TROLLM_TEST_MODEL`.

```sh
cargo test --locked -p trollm-models --features llama --lib
cargo test --locked -p trollm-models --features bitnet --lib
TROLLM_TEST_BITNET_MODEL=/models/ggml-model-i2_s.gguf \
  cargo test --locked -p trollm-models --features bitnet --lib \
  matches_reference_receipt -- --ignored --test-threads=1
TROLLM_TEST_BITNET_MODEL=/models/ggml-model-i2_s.gguf TROLLM_TEST_MODEL=/models/coder.gguf \
  cargo test --locked -p trollm-models --features bitnet --lib \
  keeps_an_ordinary_grammar_coder -- --ignored --test-threads=1
```

Create an installable example bundle from the repository root. Choose the
resulting tar file in the app's flow import screen.

```sh
python3 scripts/android/make_starter_bundles.py --bitnet-pilot --output /tmp/bitnet-reasoning.tar
```

The bridge test installs this archive, pauses the run in a separate process,
then exits that process. A fresh runtime explicitly resumes the same run and
checks the saved engine, report and journal. This command optimizes SHA-256
during test-profile verification of the 1.19 GB file.

```sh
TROLLM_TEST_BITNET_MODEL=/models/ggml-model-i2_s.gguf \
  TROLLM_TEST_BITNET_BUNDLE=/tmp/bitnet-reasoning.tar \
  cargo --config profile.test.package.sha2.opt-level=3 test --locked \
  -p trollm-uniffi --features bitnet --test integration bitnet_bundle_resumes \
  -- --ignored --test-threads=1
```

To build the ARM64 debug app in an Android build environment, run the following
from `apps/android`. Follow the Android guide to generate the distributable
notices and inspect the APK.

```sh
./gradlew --no-daemon --max-workers=2 -Ptrollm.rustFeatures=bitnet \
  -Ptrollm.androidAbis=arm64-v8a :app:assembleDebug
```

The source-built Linux desktop host accepts the same bundle when built with
`cargo build --locked -p trollm-desktop --no-default-features --features bitnet`.
It retains the selected engine when passing verified files to the runtime.
Opt-in Rust model-call receipts can report first-sampled-token timing for
both the ordinary coder and the BitNet reasoner. The measure starts at native
generation entry and ends at the first sampled non-EOG token. The app's
regular journal and the core's text-capture policy keep their existing
defaults. [Run evidence](RUN-EVIDENCE.md)

To run the desktop model-store and HTTP test with the pinned model, use a
temporary directory with room for a private copy of the file. The SDK test
below exercises the real model-call receipt and a synthetic missing-budget
input. Both tests use the existing weights.

```sh
TROLLM_TEST_BITNET_MODEL=/models/ggml-model-i2_s.gguf \
  TROLLM_TEST_BITNET_BUNDLE=/tmp/bitnet-reasoning.tar \
  cargo --config profile.test.package.sha2.opt-level=3 test --locked \
  -p trollm-desktop --no-default-features --features bitnet --test http \
  desktop_import_verifies_the_pinned_bitnet_file -- --ignored --test-threads=1
TROLLM_TEST_BITNET_MODEL=/models/ggml-model-i2_s.gguf \
  cargo --config profile.test.package.sha2.opt-level=3 test --locked \
  -p trollm-uniffi --features bitnet --test integration bitnet_receipt_verifies \
  -- --ignored --test-threads=1
```

For compiled Linux pilot binaries, pass `--component desktop --backend bitnet`
to both desktop notice commands. Collection checks the compiled feature
identity and includes the pinned Microsoft runtime license and vendored source
fingerprint. Use the architecture of the binary with the notice tool’s `--platform` option.

The official tokenizer renders one user message as
`User: …<|eot_id|>Assistant: `, without an implicit BOS token.
The distributed GGUF embeds a different template and omits its pre-tokenizer
identifier. The pilot selects the official template and Llama-3 BPE only for
the verified I2_S model. Its 210 packed projection matrices multiply F32
activation rows quantized to I8. The model's feed-forward gate uses ReLU².
[Microsoft tokenizer](https://huggingface.co/microsoft/bitnet-b1.58-2B-4T/blob/04c3b9ad9361b824064a1f25ea60a8be9599b127/tokenizer_config.json),
[model configuration](https://huggingface.co/microsoft/bitnet-b1.58-2B-4T/blob/04c3b9ad9361b824064a1f25ea60a8be9599b127/config.json)
and [native source](../crates/trollm-models/vendor/README.md).

The desktop deployment smoke accepts `--expect-backend bitnet`. Its direct
calculator check needs no model. Adding `--real-model` explicitly permits a
model transfer and runs the installed **BitNet prose reasoning** flow. Set
`TROLLM_DESKTOP_BROWSER_REAL_MODE=bitnet` to run the corresponding browser
journey against a prepared, disposable host.

## Host observations

The fixed receipt prompt in the Rust test contains a total of 80.09 and a budget
of 80.00. On Linux x86-64 the pilot and the independent reference produced the
same 34 prompt token IDs and the greedy IDs 9642, 13 and 128009, yielding
`Yes.` and an end of turn. A second prompt said the budget was missing and
asked whether the receipt was over budget. Both produced `Yes, the receipt is
over budget.` All nine generated IDs including the end of turn matched.
That answer makes an unsupported claim. A separate run with the example's
full authored prompt answered that the missing budget made the comparison
unclear. Its opt-in receipt measured 21,618 ms to the first non-EOG token
and matched the captured request and response hashes. These are different
prompts on the same model. Across the two prompts the largest
absolute difference in the selected-token logits was 0.44127 at the printed precision.

The reference was Microsoft's pinned runtime and its pinned llama.cpp
submodule, compiled with both TL options off. Its 2B4T graph was corrected to
the model's declared ReLU² gate. The reference received the Llama-3
pre-tokenizer override. Both runs used a 512-token context, two compute
threads, identical rendered bytes and greedy decoding. The standalone probe
prints the input IDs and each selected token's ID and logit.
[Comparison probe](../crates/trollm-models/tests/bitnet-reference.cpp).

In one separate call through trollm's Rust model slot, the receipt prompt took
8,973 ms to prefill and 1,253 ms to generate two output tokens and stop. The
container had a two-vCPU quota on an Intel Broadwell guest and the slot
configured four threads. The native build disabled AVX, AVX2, FMA and F16C.
A mixed-slot process held both the official BitNet model and Qwen3.5-0.8B
Q4_K_M (SHA-256 `bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517`).
The reasoner returned the reference receipt answer and the coder emitted
`ok` under a grammar. The process reached 1,883,420 KiB peak RSS. These are
short host observations. Phone latency, thermal behavior, memory and advisory
quality remain open.

The resumed bundle's journal recorded 88 prompt tokens, 45 generated tokens
and a 62.812-second model call including preparation. File verification took
8.925 seconds, loading took 0.908 seconds, prefill took 23.208 seconds and
generation took 29.573 seconds. The report correctly identified the overrun.
The same Qwen control generated identical token IDs and selected logits at
five printed decimals in the ordinary and pilot native builds.
With unoptimized test-profile SHA-256, verification took 66.649 seconds and
prefill took 23.315 seconds. The journal recorded a cooperative timeout before
the first output token. Preparation counts against the authored 90-second
task limit.

## Compare tool-free requests locally

Build the optional probe with the BitNet feature to compare both installed GGUF
models through the same native library. The separate evidence runner supplies
verified tool-free requests, pins the probe executable and both models, and
scores the retained responses against the case pack it owns.

```sh
cargo --config profile.dev.package.sha2.opt-level=3 build --locked \
  -p trollm-models --features bitnet --example bitnet_evidence_replay_probe
```

Use `target/debug/examples/bitnet_evidence_replay_probe` for both candidates in the
Linux evidence runner. The probe times its own check of the official BitNet
file separately from model loading. The ordinary model uses `LlamaCppSlot`
and the pinned Microsoft GGUF uses `BitNetSlot`. Each slot applies its own
chat template and tokenizer to the same model request. Every trial starts
a fresh process.
Its Linux `VmHWM` value is the peak resident set of that process in bytes.
The native first-sampled-token timing excludes model verification and loading.
The runner's wall-clock watchdog covers process launch, verification, loading
and generation.

## Physical Android and Snapdragon measurements

The ARM64 debug APK requires a physical Android 13+ arm64 device for phone
acceptance. Use a dedicated evaluation app or process approved by the owner.
Record the APK and model digests, ABI, SoC, Android version and thermal state.
For CPU inference, pair the task timing and generation settings with app memory
at the measurement point. Android `dumpsys meminfo` reports sampled process PSS
and RSS. Record the sampling interval if reporting a maximum across samples.
[Android memory diagnostics](https://developer.android.com/tools/dumpsys#memory).

A Qualcomm HTP measurement requires a supported Snapdragon device, the
matching QAIRT/Hexagon runtime and a compiled Genie model bundle for that
device and runtime. The pilot's I2_S GGUF uses the CPU path. Run the separate
compiled model locally with `genie-t2t-run --profile` to measure time to first
token and token rate. If the backend supports DSP heap profiling, report its
scope and units separately from Android process memory. Capture the firmware,
runtime and compiled bundle identities with the measurements.
[Qualcomm on-device LLM deployment](https://github.com/qualcomm/ai-hub-apps/blob/release/tutorials/llm_on_genie/README.md),
[HTP backend profiling](https://docs.qualcomm.com/bundle/publicresource/topics/80-63442-10/htp_backend.html).
