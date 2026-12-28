# Third-party notices and dependency inventory

This prototype uses the projects credited below. Third-party software and model
weights retain their own licenses; trollm's [Apache-2.0 license](LICENSE) does
not replace them. This is the source-level attribution guide. The APK build
generates notices from the resolved build inputs. The signed APK contains
`assets/THIRD_PARTY_NOTICES.txt` and `assets/third-party-manifest.json`.
[Read the notices inside the APK](docs/INSTALL-ANDROID.md#read-the-apk-notices).

Versions below come from `Cargo.lock`, the Android Gradle files and the starter
setup descriptors. They describe this checkout; feature selection, target ABI,
Gradle resolution and the APK build type affect what is actually shipped.
A lock file or an SBOM does not establish a byte-reproducible build.

## Rust application libraries

These are the external direct dependencies of the runtime crates.
Links identify the upstream projects and the versioned published source where
available. The license column records the upstream license family; retain the
actual license, copyright and any NOTICE files from the exact package when
preparing a distribution. License identifiers were checked against the cached,
locked Cargo package manifests.
The generated APK notice file includes the resolved transitive Rust graph,
standard-library copyright and license bundle from the installed Rust toolchain,
Android POM declarations and embedded notices, native source notices and the
NDK notice files. This table is a shorter direct-dependency guide.

The flow review and Linux desktop servers use the locked dependencies below.
License identifiers were read from their Cargo manifests. The inspection companion
does not enable native inference; the desktop application does. Tokio is also a direct dependency of `trollm-mcp` and
is therefore part of the Android runtime dependency graph.

| Project | Locked version | Use | License |
| --- | --- | --- | --- |
| axum | 0.8.9 | Inspection HTTP API | MIT |
| Tokio | 1.53.2 | HTTP runtime and bounded work | MIT |
| tower-http | 0.6.11 | Static assets, limits and headers | MIT |
| tempfile | 3.27.0 | Transient import staging | MIT OR Apache-2.0 |
| tar | 0.4.46 | Strict upload archive preflight | MIT OR Apache-2.0 |
| rustix | 1.1.5 | Descriptor-based mapped-directory reads | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT |
| getrandom | 0.3.4 | Device pairing codes and grants on the personal server | MIT OR Apache-2.0 |

The flow review browser uses React and React DOM 19.3.1, React Flow
(`@xyflow/react`) 12.12.0 and Dagre (`@dagrejs/dagre`) 1.1.5, all MIT-licensed
according to the installed locked packages. Its exact dependency tree is in
`apps/flow-review/web/package-lock.json`. Vite, TypeScript, ESLint, Vitest and
Playwright are development/build/test tools. Retain upstream notices when
distributing browser assets or the container image.

Since 2.4, Android embeds the browser editor and Perfetto v59.1. The APK carries
the browser dependency notices in `assets/embedded/editor/third-party-notices.txt`,
the editor Wasm notices in `assets/embedded/editor/editor/LICENSE.txt` and
the [Perfetto license](licenses/upstream/perfetto-v59.1-LICENSE.txt) in
`assets/embedded/perfetto/LICENSE.txt`. The [asset preparation script](apps/flow-review/web/scripts/prepare-assets.py)
verifies the upstream archive and adapts the loader, small-screen layout,
script policy, trace caching and local connection behavior. The Android
viewer keeps SQL history in the open document. The upstream application
and project remain available at [Perfetto](https://perfetto.dev/).

The desktop browser uses React and React DOM 19.3.1 with its own pinned tree in
`apps/desktop/web/package-lock.json`. Its image includes browser notices and a
separate Rust/native notice inventory generated from the actual compiled release.
The desktop's direct cryptographic dependencies are ring 0.17.14 (its package
includes ISC, MIT and OpenSSL notices) and zeroize 1.9.1 (Apache-2.0 OR MIT).
The native build also compiles `find_cuda_helper` 0.2.0; the pinned upstream
MIT and Apache-2.0 texts are recorded in `licenses/upstream/sources.json`.
This build helper does not enable CUDA in the CPU image.

The Flow Review and desktop images use the pinned Chainguard Wolfi
`glibc-dynamic` runtime with GNU libc 2.44-r37, libgcc 16.2.0-r5 and
libstdc++ 16.2.0-r5. Desktop additionally uses the official Wolfi libgomp
16.2.0-r5 package for GNU OpenMP. The runtime packages retain their
license declarations, package records and available vendor SPDX documents.
The images include the GNU license texts and source attribution under
`/usr/share/licenses/trollm-runtime/`.
[Runtime licenses, source identities and provenance](licenses/runtime/README.md)

| Project | Locked version | Use | Upstream license / source |
| --- | --- | --- | --- |
| anyhow | 1.0.104 | Error handling | MIT OR Apache-2.0; [source](https://docs.rs/crate/anyhow/1.0.104/source/) |
| thiserror | 2.0.21 | Error types | MIT OR Apache-2.0; [source](https://docs.rs/crate/thiserror/2.0.21/source/) |
| Serde | 1.0.229 | Serialization | MIT OR Apache-2.0; [source](https://docs.rs/crate/serde/1.0.229/source/) |
| serde_json | 1.0.152 | JSON | MIT OR Apache-2.0; [source](https://docs.rs/crate/serde_json/1.0.152/source/) |
| serde_yaml | 0.9.34+deprecated | YAML plans and registries | MIT OR Apache-2.0; [source](https://docs.rs/crate/serde_yaml/0.9.34+deprecated/source/) |
| uuid | 1.28.0 | Run, worker and application identifiers | MIT OR Apache-2.0; [source](https://docs.rs/crate/uuid/1.28.0/source/) |
| RustCrypto sha2 | 0.10.9 | Integrity hashes | MIT OR Apache-2.0; [source](https://docs.rs/crate/sha2/0.10.9/source/) |
| jsonschema | 0.58.6 | Tool argument validation | MIT; [source](https://docs.rs/crate/jsonschema/0.58.6/source/) |
| reqwest | 0.12.28 | MCP HTTP transport and optional desktop model client | MIT OR Apache-2.0; [source](https://docs.rs/crate/reqwest/0.12.28/source/) |
| hyper | 1.12.0 | Native HTTP transport | MIT; [source](https://docs.rs/crate/hyper/1.12.0/source/) |
| hyper-util | 0.1.21 | HTTP connection adapters | MIT; [source](https://docs.rs/crate/hyper-util/0.1.21/source/) |
| http-body-util | 0.1.5 | HTTP body handling | MIT; [source](https://docs.rs/crate/http-body-util/0.1.5/source/) |
| bytes | 1.12.1 | Transport buffers | MIT; [source](https://docs.rs/crate/bytes/1.12.1/source/) |
| Tokio | 1.53.2 | Native asynchronous transport | MIT; [source](https://docs.rs/crate/tokio/1.53.2/source/) |
| tokio-rustls | 0.26.6 | TLS transport adapter | MIT OR Apache-2.0; [source](https://docs.rs/crate/tokio-rustls/0.26.6/source/) |
| rustls | 0.23.45 | TLS implementation | Apache-2.0 OR ISC OR MIT; [source](https://docs.rs/crate/rustls/0.23.45/source/) |
| webpki-roots | 1.0.9 | Mozilla trust anchors | CDLA-Permissive-2.0; [source](https://docs.rs/crate/webpki-roots/1.0.9/source/) |
| libc | 0.2.190 | Native OS interfaces | MIT OR Apache-2.0; [source](https://docs.rs/crate/libc/0.2.190/source/) |
| getrandom | 0.4.3 | Transient correlation IDs for Android diagnostic traces | MIT OR Apache-2.0 · [source](https://docs.rs/crate/getrandom/0.4.3/source/) |
| base64 | 0.22.1 | Bridge encoding | MIT OR Apache-2.0; [source](https://docs.rs/crate/base64/0.22.1/source/) |
| cc | 1.7.0 | Build-time C compiler invocation | MIT OR Apache-2.0; [source](https://docs.rs/crate/cc/1.7.0/source/) |
| url | 2.5.8 | MCP endpoint validation and application URL handling | MIT OR Apache-2.0; [source](https://docs.rs/crate/url/2.5.8/source/) |
| Mozilla UniFFI | 0.28.3 | Rust runtime interface and Kotlin binding generation | MPL-2.0; [pinned upstream source](https://github.com/mozilla/uniffi-rs/tree/0d38fc51ec057c271233b70db51b13ef403e360d), [published source](https://docs.rs/crate/uniffi/0.28.3/source/) |
| MiniJinja and minijinja-contrib | 2.12.0 each | Model chat templates; optional `chat-template` / `llama` features | Apache-2.0; [MiniJinja source](https://docs.rs/crate/minijinja/2.12.0/source/), [contrib source](https://docs.rs/crate/minijinja-contrib/2.12.0/source/) |
| llama-cpp-2 and llama-cpp-sys-2 | 0.1.159 each | Optional `llama` inference backend | MIT OR Apache-2.0 for the Rust wrappers; [upstream](https://github.com/utilityai/llama-cpp-rs), [sys package](https://docs.rs/crate/llama-cpp-sys-2/0.1.159/source/) |

UniFFI is licensed under the [Mozilla Public License 2.0](https://www.mozilla.org/MPL/2.0/).
A binary distribution needs the applicable MPL notices and a way for recipients
to obtain its covered source, including any modifications. The upstream project
and exact version above identify that source; the release notice bundle must
record the actual source availability arrangement. Do not relabel UniFFI as
Apache-2.0 merely because trollm uses that license.

`Cargo.lock` also includes transitive libraries and host/test/build dependencies.
For example, the HTTP stack includes rustls 0.23.45 and ring 0.17.14; ring contains
third-party cryptographic code with its own notices. YAML parsing also brings
in unsafe-libyaml. These embedded components need their own source/license
inspection; the direct-dependency table does not cover them. Another thiserror
version, 1.0.69, is present transitively.

The following notice is reproduced from jsonschema 0.58.6's `LICENSE`:

```text
MIT License

Copyright (c) 2020-2026 Dmitry Dygalo

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Android application libraries

The declarations are in [the app build file](apps/android/app/build.gradle.kts).
Declared versions are not a substitute for a resolved runtime graph: Gradle can
select newer compatible transitive versions.

| Project / artifact | Declared version | Attribution and license source |
| --- | --- | --- |
| OpenID Foundation AppAuth (`net.openid:appauth`) | 0.11.1 | OAuth authorization; [Apache-2.0 license at 0.11.1](https://github.com/openid/AppAuth-Android/blob/0.11.1/LICENSE) |
| Java Native Access (`net.java.dev.jna:jna`, AAR) | 5.17.0 | Native bridge used by generated Kotlin bindings; [license at 5.17.0](https://github.com/java-native-access/jna/blob/5.17.0/LICENSE), [source](https://github.com/java-native-access/jna/tree/5.17.0) |
| AndroidX Core KTX | 1.16.0 | [AndroidX source and licensing](https://android.googlesource.com/platform/frameworks/support/) |
| AndroidX Activity Compose | 1.10.1 | AndroidX, Apache-2.0 |
| AndroidX Lifecycle Runtime Compose | 2.8.7 | AndroidX, Apache-2.0 |
| AndroidX Lifecycle ViewModel SavedState | 2.8.7 | AndroidX, Apache-2.0 |
| AndroidX Security Crypto | 1.1.0-alpha07 | AndroidX, Apache-2.0; inspect its resolved cryptography dependencies too |
| Compose UI, Material 3 and UI Tooling Preview | BOM 2025.04.01 | AndroidX, Apache-2.0; [official BOM mapping](https://developer.android.com/develop/ui/compose/bom/bom-mapping) |
| Compose UI Tooling | BOM 2025.04.01; debug only | AndroidX, Apache-2.0; include when distributing a debug APK |
| Kotlin runtime | Gradle Kotlin plugin 2.1.20; resolve actual runtime modules | [JetBrains Kotlin source and Apache-2.0 license](https://github.com/JetBrains/kotlin) |

The Compose BOM is a version constraint platform, not an additional UI runtime.
The [official April 2025 release announcement](https://android-developers.googleblog.com/2025/04/whats-new-in-jetpack-compose-april-25.html)
identifies Compose 1.8 with this BOM. Obtain individual UI/Material 3 artifact
versions from the selected runtime configuration rather than applying 1.8 to
every Compose artifact.

JNA's pinned license offers Apache-2.0 or LGPL 2.1 or later; the Apache-2.0 option
is available for this dependency. Its upstream license includes this notice:

> You can freely decide which license you want to apply to the project.

This choice does not replace notices for JNA's embedded native code, including
libffi. Inspect the actual AAR and its corresponding source release for those
notices. The Apache-2.0 license text is included locally in [LICENSE](LICENSE).

JUnit 4.13.2 and `org.json:json:20250517` are declared only for JVM tests.
Gradle, Android Gradle Plugin, CMake, the Rust compiler, bindgen and SDK/NDK build
tools are build inputs; their presence does not mean all their code is shipped.
Runtime libraries copied from those tools do need to be inventoried.

## Native code in the llama build

The two files in [the Moray kernel clock reader](crates/trollm-mcp/vendor/rpa-kernel-clock/NOTICE)
were originally authored in Insitu's Moray RPA project. Insitu authorized their
distribution under Apache-2.0 on 2026-11-15. The directory retains their original
source hashes, a scoped notice and the license text. This grant covers these two
files; it does not relicense the rest of Moray RPA.

`llama-cpp-sys-2` compiles a vendored copy of **llama.cpp / GGML**. The wrapper
version, 0.1.159, is not a llama.cpp release number. Both locked Rust packages
record upstream wrapper commit `3cfdd729d65e35da407e5f820edf73201bfa54f6` in their
`.cargo_vcs_info.json`; see the [pinned wrapper source](https://github.com/utilityai/llama-cpp-rs/tree/3cfdd729d65e35da407e5f820edf73201bfa54f6).
The upstream base is included in the published `llama-cpp-sys-2` 0.1.159
crate archive, whose Cargo checksum is
`1a96d43d9370ff79293fe9777c9a4bda9d3bacb7100b61ed1e3690df39e9ad9e`.
This identifies the packaged source without substituting current `master`.
The pinned wrapper tree points to llama.cpp commit
[`26394b4e6749a41c3633db040e0987500a5f7013`](https://github.com/ggml-org/llama.cpp/tree/26394b4e6749a41c3633db040e0987500a5f7013).

The BitNet I2_S CPU port follows Microsoft's MIT-licensed packed
format and activation quantization. The build uses one copy of llama.cpp.
The official model is a separate download. [Microsoft license](licenses/upstream/microsoft-BitNet-LICENSE.txt)
and [native source provenance](crates/trollm-models/vendor/README.md).

The following text is reproduced from that exact package's `llama.cpp/LICENSE`:

```text
MIT License

Copyright (c) 2023-2026 The ggml authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

GGML and enabled bundled backend/third-party code must also be inspected for
additional notices when preparing the APK's complete notice bundle.

The Android build explicitly copies **`libc++_shared.so`** into each llama ABI
package from **NDK 28.2.13676358 (r28c)**. LLVM libc++ and its incorporated runtime
components require their own notices. Collect the installed NDK's license/NOTICE
material for the actual library and preserve its applicable LLVM and third-party
license texts. See the [NDK license guidance](https://developer.android.com/ndk/guides)
and [LLVM license](https://llvm.org/LICENSE.txt). An SBOM of Maven artifacts or
Rust crate names alone misses this shared library.

## Separately downloaded model weights

GGUF weights are separately fetched during model preparation; they are not Rust
or Android application libraries and are not covered by trollm's license. The
starter descriptors pin these files. No weights need to be downloaded to inspect
this attribution.

| Starter use | Original model author / upstream | Quantized artifact publisher and pinned source |
| --- | --- | --- |
| Text-summary, browser-summary and check-total coder | Qwen team, [Qwen/Qwen3.5-0.8B](https://huggingface.co/Qwen/Qwen3.5-0.8B) | Unsloth, [`Qwen3.5-0.8B-Q4_K_M.gguf` at `ed4bdcdbcce9f095bb49e8759176c64e45fa294b`](https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/tree/ed4bdcdbcce9f095bb49e8759176c64e45fa294b) |
| Browser-summary and check-total reasoner | Google DeepMind, [google/gemma-4-E2B-it](https://huggingface.co/google/gemma-4-E2B-it) | Unsloth, [`gemma-4-E2B-it-Q4_K_M.gguf` at `0314792d7f1f7e229411f620751375812bb9faf2`](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/tree/0314792d7f1f7e229411f620751375812bb9faf2) |

The [pinned Qwen quantization model card](https://huggingface.co/unsloth/Qwen3.5-0.8B-GGUF/blob/ed4bdcdbcce9f095bb49e8759176c64e45fa294b/README.md)
identifies Qwen/Qwen3.5-0.8B as the base model and Apache-2.0 as the license,
linking the [Qwen upstream license](https://huggingface.co/Qwen/Qwen3.5-0.8B/blob/main/LICENSE).
The [pinned Gemma quantization card](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/0314792d7f1f7e229411f620751375812bb9faf2/README.md)
identifies google/gemma-4-E2B-it as its base model and Apache-2.0 as its license,
linking [Google's Gemma 4 license](https://ai.google.dev/gemma/docs/gemma_4_license).

The setup descriptors record these SHA-256 values:

- Qwen: `bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517`
  (532,517,120 bytes).
- Gemma: `740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8`
  (3,106,738,272 bytes).

These pins identify the configured quantizations, not a verified derivation from
an exact original-model revision: the setup descriptors do not record that
revision or the quantization toolchain. Preserve the model's own license and any
notices if redistributing weights, and review those terms again when replacing a
setup pin or selecting a different model.

### Summary-30 benchmark inputs

The 30 [notice texts](crates/trollm-uniffi/src/summary_benchmark/tasks.json),
[summary prompt](flows/starters/text-summary/prompts/minimal-summary.md)
and [task order](crates/trollm-uniffi/src/summary_benchmark/profile.json)
come from [Alechko375’s Summary-30 kit](https://huggingface.co/spaces/Alechko375/TroLLM-Edge-AI-Benchmark/tree/5ed6aa0ff6bb7c1200af6cc47ce62422b782d947/protocol).
The project has permission to distribute these inputs with the trollm app
and its public source. This permission covers the pinned inputs only.
It does not cover contributed results or model weights.

### Summary-30 benchmark downloads

The [phone benchmark profile](crates/trollm-uniffi/src/summary_benchmark/profile.json)
records six further configuration pins, including exact URLs, SHA-256 values
and file sizes. These files are fetched by explicit model preparation.

| Configuration | Pinned model source | Model terms |
| --- | --- | --- |
| Microsoft BitNet b1.58 2B4T I2_S | [Microsoft GGUF](https://huggingface.co/microsoft/BitNet-b1.58-2B-4T-gguf/tree/a1f2f1c765812aa8af3f6eda4a313707064bba15) | MIT according to the pinned model repository metadata. |
| Qwen3.5 2B Q4_0 | [Unsloth Qwen3.5-2B-GGUF](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/tree/31e04817b38d226cdd13454bcc3982ebaa5a386b) | Apache-2.0 according to the pinned model repository metadata. |
| Qwen3.5 2B Q3_K_M | [Unsloth Qwen3.5-2B-GGUF](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/tree/87e547fc268695ff509f27665c7002e98ed078bc) | Apache-2.0 according to the pinned model repository metadata. |
| Qwen3.5 2B Q4_K_M | [Unsloth Qwen3.5-2B-GGUF](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/tree/802854bfd388ed92748de119df31327962811548) | Apache-2.0 according to the pinned model repository metadata. |
| Granite 3.3 2B Instruct IQ3_M | [Bartowski IBM Granite GGUF](https://huggingface.co/bartowski/ibm-granite_granite-3.3-2b-instruct-GGUF/tree/c9ab2f37fda41c1f933176b69cb3b658cae9433c) | The [IBM base model](https://huggingface.co/ibm-granite/granite-3.3-2b-instruct/tree/707f574c62054322f6b5b04b6d075f0a8f05e0f0) declares Apache-2.0. The pinned quantized revision lacks a declared license and attribution file. |
| Gemma 2 2B IT IQ3_M | [Bartowski Gemma 2 GGUF](https://huggingface.co/bartowski/gemma-2-2b-it-GGUF/tree/bee38c60c828c76c0a632fdb9f2be7c5f7b7d19f) | The [Google Gemma terms](https://gemma.ai/resources/terms/) apply to Gemma 2 and its derivatives, including use restrictions. The pinned quantized revision lacks a declared license and attribution file. |

On 21 December 2026 the publisher's later
[Granite card](https://huggingface.co/bartowski/ibm-granite_granite-3.3-2b-instruct-GGUF/blob/4e06dce39d4c5fcf65ca1cc69b92962e411d38e1/README.md)
identified the license as Apache-2.0. The later
[Gemma 2 card](https://huggingface.co/bartowski/gemma-2-2b-it-GGUF/blob/855f67caed130e1befc571b52bd181be2e858883/README.md)
identified the Gemma terms. In both repositories the IQ3_M file at that
revision matched the original download's filename, size and LFS SHA-256.
The app still uses the original pins. Matching repository metadata does
not establish the original conversion toolchain or confer additional rights.

The terms of the separately downloaded Gemma 2 model differ from the
[Apache-2.0 license for Gemma 4](https://gemma.ai/resources/apache-2/).
Consult the relevant model terms before using or redistributing model files.

## Notices accompanying an APK

The checkout provides [an Android SBOM exporter](scripts/android-sbom.gradle).
It resolves the selected `debugRuntimeClasspath` or `releaseRuntimeClasspath`
and emits a CycloneDX 1.5 graph of Maven component coordinates. It does not collect
licenses, copyright/NOTICE text, AAR-embedded native dependencies, Rust dependencies,
model weights or the NDK runtime. It also describes resolution, not an inspection
of the finished APK. It is used alongside the separate notice collection below.

The build's `exportAndroidNotices` task reads the resolved Maven POM licenses
and embedded AAR/JAR notices. [The notice collector](scripts/android/make_apk_notices.py)
combines those with exact Rust package texts, pinned supplemental upstream
licenses, the installed Rust toolchain’s standard-library copyright and license
bundle, vendored native notices and the installed NDK notices. The generated
`THIRD_PARTY_NOTICES.txt` and `third-party-manifest.json` are packaged as APK assets.
APK validation checks that the embedded notice text matches the build output and
its manifest digest. Future Android releases distribute the notice bundle
inside the APK; the 1.1.0 release also supplies separate copies. See the
[APK extraction instructions](docs/INSTALL-ANDROID.md#read-the-apk-notices).

Some crate archives omit their workspace license text. The corresponding exact
upstream revisions and retained texts are in [the supplemental inventory](licenses/upstream/sources.json).
This includes UniFFI's MPL-2.0 text and source reference, the llama Rust wrappers,
SIMD helpers, jsonschema helpers, and JNA/libffi. No GGUF weights are included in
the APK or the notice bundle. Model downloads retain their own terms and pins.

## Flow Editor and trace viewer

The browser distribution includes the Rust editor and its dependency
and toolchain notices in `editor/LICENSE.txt`. The build reads the package
manifests reported by Cargo for the Wasm target. Browser JavaScript
dependency notices are in `third-party-notices.txt`.

The on-demand viewer uses the [Perfetto v59.1 release](https://github.com/google/perfetto/releases/tag/v59.1).
The build checks the exact archive digest, keeps the
[upstream license and third-party notices](licenses/upstream/perfetto-v59.1-LICENSE.txt)
in `perfetto/LICENSE.txt`, moves the inline bootstrap to a local script,
disables an optional internal extension loader and replaces the example
token with a plain text hint. The bundled viewer uses the editor's static
asset cache and disables Perfetto's recent-trace storage. Its loading error
page omits the site storage dump and the site-wide reset action.
The embedded layout hides the overview and status strip when height is limited.
On Android's `ranchu` emulator the host requests Perfetto's own Canvas 2D
renderer for the open viewer to avoid clipped WebGL rectangles.
The [preparation script](apps/flow-review/web/scripts/prepare-assets.py)
records the unmodified release checksum and these changes.
