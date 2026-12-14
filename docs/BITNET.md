# Run BitNet on Android or Linux

Try a two-billion-parameter language model on a local CPU. Microsoft trained
BitNet b1.58 2B4T with three possible values for its ternary weights. The
packed GGUF that trollm uses is about **1.19 GB**. The regular 2.1.1 packages
include the engine. You choose whether to download the weights.
[Microsoft model card](https://huggingface.co/microsoft/bitnet-b1.58-2B-4T) · [Example flow bundle](../examples/bitnet-reasoning.tar)

| Where you run trollm | What you need |
| --- | --- |
| Android phone or emulator | The ordinary signed APK, Android 13 or later, with the app running as a 64-bit ARM or x86 process. The 32-bit ARM build continues to run ordinary llama.cpp models. [Android installation](INSTALL-ANDROID.md) |
| Linux desktop or server | The standard CPU image on amd64 or arm64 and a persistent data volume. Docker selects the image for the host. [Install and start](../apps/desktop/README.md#install-and-start) |

## Try it on Android

1. Open the **BitNet prose reasoning** bundle page and choose **Download raw
   file** to save the tar archive. Leave it packed. [Download the example](../examples/bitnet-reasoning.tar)
2. In the flow library, choose **Manage flows → Import flow file** and select
   the archive. Open **BitNet prose reasoning**.
3. Enter a question with a checkable answer, such as “The budget is 80.00.
   The receipt is 80.09. Is it over budget?” Confirm the model download in
   setup. Android needs the 1.19 GB file plus 256 MiB free, about 1.36 GiB
   available before the transfer. Working memory is a separate requirement.
4. Tap **Start run** when the model is ready. Open the saved report. For a
   second case, leave out the budget and see whether the answer acknowledges
   the missing information. After setup you can try both cases offline.

## Try it on Linux

Start the desktop container and unlock its browser interface. Choose **Import
flow**, select the same tar archive and import it. Open **BitNet prose
reasoning**, enter the receipt question, download the reasoner and start the
run. The named data volume retains verified models and saved runs across
container restarts. [Example bundle](../examples/bitnet-reasoning.tar) · [Desktop setup](../apps/desktop/README.md#install-and-start)

## Use it in your own flow

Give the BitNet slot one bounded question and the evidence to answer it. The
setup selects `"engine": "bitnet"` and pins the official Microsoft **2B4T
I2_S** file by size and SHA-256. The engine accepts contexts of **1–4,096
tokens**. The example uses 2,048 and gives its single prose task up to five
minutes to generate within a seven-minute run. You can cancel during the run.
Opening a flow lets you inspect its model
before downloading it. [Example setup and model pin](../flows/examples/bitnet-reasoning.setup.json) · [Task and output](../flows/tasks/bitnet-reasoning.tasks.yaml)

BitNet returns prose. To use a calculator or MCP service in the same flow,
give that tool to a llama.cpp coder or use a fully bound direct-tool step.
Pass the checked result to the tool-free BitNet task through a binding. You
can choose an ordinary coder and a BitNet reasoner in the same process.
Allow memory for both when their weights are resident. [Model preparation](MODEL-PREPARATION.md) · [Direct tools](DIRECT-TOOL-EXECUTION.md)

## Compare the result on your device

Use the same inputs and output limits with each candidate. Include a case
whose answer is missing. Check the answers first, then compare first-token
time, token counts and complete-task time. Record whether the model was
already loaded. File size tells you the download cost. The model's runtime
buffers and the other active slots also contribute to peak memory.

In an earlier Linux reference check the official implementation and trollm
returned the same short answer for the over-budget case. They also agreed on
an unsupported conclusion for a differently worded missing-budget case. That
pair of observations is a reason to try the exact task you intend to use.
[Reference checks and measured conditions](BITNET-PILOT.md#host-observations) · [Compare a captured task](DIAGNOSTIC-AND-HOSTED.md)
