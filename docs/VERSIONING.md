# Product version and build identity

Use the version above **Assets** on the GitHub release page to find a download.
The release links the source tag, Android files and the exact container images
that were published together. The workspace manifest identifies the version of
a source checkout. [Releases](https://github.com/e2llm/trollm/releases) · [Workspace manifest](../Cargo.toml)

In **2.0**, the ordinary Android app gained saved model requests and local
prompt reruns. **2.1** adds Android share input and output, single-flow mode,
a step-correlated hardware timeline and workstation replay of captured tool
calls. Existing v1 flow formats continue to work.
[Run a flow on Android](INSTALL-ANDROID.md#first-run) · [Replay recorded tools](RECORDED-TOOL-REPLAY.md)

Version **2.1.1** packages BitNet for tool-free model steps on 64-bit Android
and Linux. The CPU desktop image supports Linux amd64 and arm64. Existing
flows and model pins continue to work. [Run the BitNet example](BITNET.md)

The **2.2.0 source** adds direct Perfetto export to Android and the Linux
desktop. The two web applications also gain the Android mascot and a choice
of system, light or dark theme. Check the release page for the downloadable
build matching your platform. [Record a trace](PERFETTO.md)

The **2.3.0 source** adds a browser [Flow Editor](FLOW-EDITOR.md), active
personal revisions, an offline Android timeline and browser visualization
for [Perfetto traces](PERFETTO.md). Personal bundles use existing v1 reader
contracts. Library revision selection and the Android timeline require the
updated app.

## Android release uploads

Download these three files from the same Android release.

| File | Use |
| --- | --- |
| `app-release.apk` | Install or update **trollm**. The APK includes the third-party notices and their manifest. |
| `build-info.json` | Match the APK with its source revision, package, update code, backend, ABIs and signing certificate. |
| `SHA256SUMS` | Verify the downloaded APK and build identity. |

The ordinary Android application ID is `com.trollm.app`. Its compatible
updates use the same signing certificate and a higher update code. Follow the
installation guide to check the checksum and certificate before installing.
[Verify the download](INSTALL-ANDROID.md#verify-the-download) · [Read the APK notices](INSTALL-ANDROID.md#read-the-apk-notices)

## Match source and images

Use the annotated `vMAJOR.MINOR.PATCH` tag named in the release notes. For
containers, copy the digest for each component from those notes to run the
same bytes later. The viewer’s `:latest` and the desktop’s `:preview` tags
follow their published channels. A source-only change can appear on the
default branch between releases.
[Flow Review image](../apps/flow-review/deploy/README.md) · [Desktop image](../apps/desktop/README.md)

When building from source, Rust and Android read the product version from
`[workspace.package].version` in `Cargo.toml`. Android also uses the integer
`[workspace.metadata.android].version-code` for updates. Check the workspace
and lockfile together from the repository root.

```sh
python3 scripts/release_version.py --check
```

Flow format identifiers and model checksums have separate lifetimes.
For example, the two historical Amazon runs identify the particular APK,
flow bundle and model files used at the time.
[Amazon run evidence](../examples/run-342/README.md)
