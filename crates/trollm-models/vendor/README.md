# Native inference source

The workspace resolves a single `llama-cpp-sys-2` package. Its base is the
published 0.1.159 source archive, SHA-256
`1a96d43d9370ff79293fe9777c9a4bda9d3bacb7100b61ed1e3690df39e9ad9e`.
The wrapper revision is `3cfdd729d65e35da407e5f820edf73201bfa54f6`. The
bundled llama.cpp revision is `26394b4e6749a41c3633db040e0987500a5f7013`.
[Published crate](https://docs.rs/crate/llama-cpp-sys-2/0.1.159/source/)
and [pinned llama.cpp](https://github.com/ggml-org/llama.cpp/tree/26394b4e6749a41c3633db040e0987500a5f7013).

Ordinary Android releases pass the app's exact source revision into the
native build. Use that value for the modified engine's build metadata even
when the working directory belongs to another Git checkout. The CMake
options remap filenames in native assertions and the Cargo build script
refreshes Android configuration when the supplied revision changes.
Debug and diagnostic builds retain the usual local paths.

The Cargo feature `bitnet` enables `TROLLM_BITNET_I2S` in CMake. The ordinary
build retains the upstream tensor types and BitNet activation. Both feature
variants use Cargo's per-build native output directory. The pilot reads the
trained 2B4T matrices in place, including each matrix's trailing float scale.
One 32-byte block represents 128 ternary weights. Each byte holds the weights
at the same lane in four consecutive groups of 32. The CPU implementation uses
that file order on x86-64 and ARM64. Each activation row has a single signed
8-bit quantization scale. The F16 tied embedding and F32 norms use existing
operators.

Within this profile, GGUF tensor type 36 identifies I2_S and the file's
`general.file_type` 40 maps to the pilot's internal I2_S file type. Ordinary
Q1_0 keeps its upstream meaning. The caller must select the pilot, and the
loader validates the 332 tensor names, dimensions and types before loading.

The file layout and signed activation convention come from Microsoft BitNet
`0b341e582afbf9e1011f24744b554c96a3477eb5`. Its pinned llama.cpp reference
is `390c307752ab78fd8189f359d6954c9ba1be74af`. The pilot adds the 2B4T
architecture alias, tokenizer handling, ReLU-squared activation, validated
weight loading and a CPU matrix product. It builds without code generation,
new instruction-set flags, GPU code, tensor repacking or a second llama library.
The wrapper and Microsoft licenses accompany the repository.
[Microsoft packing code](https://github.com/microsoft/BitNet/blob/0b341e582afbf9e1011f24744b554c96a3477eb5/src/ggml-bitnet-mad.cpp)
and [source notices](../../../THIRD_PARTY_NOTICES.md).

On update, compare the directory against the checksum-verified published
crate. Preserve the model-level opt-in, upstream numeric type identities,
weight allocation bounds and the CPU backend's extra-buffer checks. Some
upstream guides refer to files omitted by the published crate. Their affected
links point to the pinned upstream source. The native changes can be reviewed
as a diff against the published package. Re-run both native variants, the
reference generation and the Android build before updating either pin.
