# Choose a model for your flow

Start with a passage you can check. In **Summarize text**, the offered Qwen
model is a 533 MB download. Run the passage with that model, then try the
271 MB option below if you want to compare answers or have less room on your
phone. Keep the input the same and pick a detail both answers should preserve,
such as a meeting time. The ordinary v2 app completed this starter, reopened
it from **Run history** and reran its saved prompt on a physical arm64 phone.
[First run on Android](INSTALL-ANDROID.md#first-run) · [Release checks](https://github.com/e2llm/trollm/releases/tag/v2.0.0)

## Start with the job you want to do

| If you want to… | Start here |
| --- | --- |
| Summarize a passage or check a total | **Qwen3.5-0.8B Q4_K_M** writes prose in **Summarize text** and selects calculator calls in **Check a total**. The app calls this role the “coder” because it can choose tools when the flow grants them. Both starters use a 4,096-token context. [Summary setup](../flows/starters/text-summary/setup.json) · [Calculator setup](../flows/starters/check-total/setup.json) |
| Get a second opinion on evidence | **Check a total** and **Browse and summarize** offer **Gemma 4 E2B IT Q4_K_M** (3.11 GB) as the tool-free reasoner. For a smaller reasoner download, the Amazon example used **Qwen3.5-2B Q3_K_M** (1.11 GB) alongside the 0.8B coder. Both recorded v342 phone runs used that pair with an 8,192-token context. [Browser setup](../flows/starters/browser-summary/setup.json) · [Amazon model files](../examples/run-342/models.json) · [Phone runs](../examples/run-342/README.md) |
| Compare an original model with one you tuned | The Linux replay examples use a converted **SmolLM2-135M F16 GGUF**. One candidate produced the expected prose but gave the calculator arguments it couldn't accept. You can check both behaviors on the same saved inputs. [Fixed-input replay](../integrations/evidence/replay/README.md#offline-coder-decisions) |

## Three other models we'd try out of the box

A good starting point for your own flow is a small **instruction-tuned text
model in a single GGUF file**, quantized as **Q4_K_M**. This is the same
compact weight encoding the starters use. Leave room in RAM for the prompt
and response as well as the weights. For a short summary, these are concrete
alternatives we expect the ordinary Android and Linux CPU builds to run
without changes to trollm.

| Candidate | Download | Why try it? |
| --- | ---: | --- |
| SmolLM2-360M-Instruct Q4_K_M | 271 MB | Try this first if you want a small download and a quick experiment with short inputs. [Model file](https://huggingface.co/bartowski/SmolLM2-360M-Instruct-GGUF/blob/7be6f65f1db715fe5dc5a4634c0d459b4eed42ec/SmolLM2-360M-Instruct-Q4_K_M.gguf) |
| Llama 3.2 1B Instruct Q4_K_M | 808 MB | Try a different model family on the same instruction while keeping the file under 1 GB. [Model file](https://huggingface.co/bartowski/Llama-3.2-1B-Instruct-GGUF/blob/067b946cf014b7c697f3654f621d577a3e3afd1c/Llama-3.2-1B-Instruct-Q4_K_M.gguf) |
| Qwen2.5-1.5B-Instruct Q4_K_M | 1.12 GB | Try a larger instruction model for summarizing or choosing among a few plausible answers. [Official model file](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/blob/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf) |

We checked the headers of those exact files. The pinned llama.cpp has loaders
for their architectures (`llama` and `qwen2`) and recognizes all three
tokenizer variants. Each file's embedded chat template rendered one user
message and an assistant prompt on a workstation using MiniJinja 2.12's
Python binding in strict mode. That is the basis for the compatibility
estimate. The check stopped before loading the weights or generating an
answer. Your first run tells you how useful the answer is and how long
you're willing to wait for it on your phone. [Native build](../crates/trollm-models/vendor/README.md) · [Architecture registry](../crates/trollm-models/vendor/llama-cpp-sys-2/llama.cpp/src/llama-arch.cpp) · [How trollm formats a prompt](../crates/trollm-models/src/chat.rs)

## Try the 271 MB model on your phone

1. In **Summarize text → Setup details → Advanced settings**, find the coder
   slot. Enter the three values below. Leave the context and sampling settings
   at their starter values for the first comparison, and tap **Save settings**.

   | Setting | Value |
   | --- | --- |
   | Model URL | `https://huggingface.co/bartowski/SmolLM2-360M-Instruct-GGUF/resolve/7be6f65f1db715fe5dc5a4634c0d459b4eed42ec/SmolLM2-360M-Instruct-Q4_K_M.gguf` |
   | Expected size (bytes) | `270590880` |
   | SHA-256 checksum | `2fa3f013dcdd7b99f9b237717fa0b12d75bbb89984cc1274be1471a465bac9c2` |

2. Download the offered file, wait for verification, then run the **same
   passage**. Which names, prices or qualifications did each answer preserve?
   For a fair speed comparison, also look at the number of tokens each model
   generated. Use **Restore defaults** to go back to the original model.
3. If you want to use the candidate with tools, try one case where a tool
   should run and one where the input is insufficient. Inspect the selected
   tool and its actual arguments. When you're happy with the result, put
   the verified model settings in your flow's `setup.json`. [Model preparation](MODEL-PREPARATION.md) · [Try a flow revision](DIAGNOSTIC-AND-HOSTED.md#from-a-run-to-a-flow-revision)

## When to choose a different route

- **Already have a GGUF you'd like to use?** Another small Llama- or Qwen-family
  instruction model is a good candidate when its architecture is in the
  linked registry and its tokenizer and template accept the same one-turn
  input. Q4_K_M is an easy first choice. If you have more RAM, a Q5_K_M or
  Q8_0 conversion of the same text model is a useful next comparison. The
  loader recognizes both encodings. Try a modest context first and leave
  room for the reply. [Weight encodings](../crates/trollm-models/vendor/llama-cpp-sys-2/llama.cpp/src/llama-model-loader.cpp)
- **Starting from another format?** For model weights in Safetensors or an
  ONNX model, look for a compatible text GGUF conversion. The ordinary app takes a pinned model URL.
  A source-built diagnostic variant also offers a local GGUF picker for
  a file matching the flow’s model size and checksum.
- **Trying BitNet?** Use a BitNet-capable build and the pinned Microsoft
  b1.58 2B4T I2_S file for a tool-free step. The pilot accepts that one file
  at contexts up to 4,096 tokens. You can pair it with an ordinary coder in
  the same flow. The standard GitHub APK and default desktop image use the
  ordinary engine. [BitNet pilot](BITNET-PILOT.md)
- **Already serving a model?** The Linux desktop can use an operator-pinned
  hosted endpoint. Start with a prose task. A tool-bearing slot also needs
  the supported grammar and local tool checks. Image, audio and embedding
  inference require different interfaces from this text-generation path.
  [Hosted settings](../apps/desktop/README.md)
