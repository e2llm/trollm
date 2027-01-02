# Product version and build identity

Use the version above **Assets** on the GitHub release page to find a download.
The release links the source tag, Android files and the exact container images
that were published together. The workspace manifest identifies the version of
a source checkout. [Releases](https://github.com/e2llm/trollm/releases) · [Workspace manifest](../Cargo.toml)

The major version changed in [2.0.0](https://github.com/e2llm/trollm/releases/tag/v2.0.0)
because the ordinary app gained a new way to test a flow. You can inspect
a saved model request, rerun its prompt locally with tools disabled and
compare answers before revising the flow. The Android application ID
and v1 flow format carried over.

**2.1** adds Android share input and output, single-flow mode,
a step-correlated hardware timeline and workstation replay of captured tool
calls. Existing v1 flow formats continue to work.
[Run a flow on Android](INSTALL-ANDROID.md#first-run) · [Replay recorded tools](RECORDED-TOOL-REPLAY.md)

Version **2.1.1** packages BitNet for tool-free model steps on 64-bit Android
and Linux. The CPU desktop image supports Linux amd64 and arm64. Existing
flows and model pins continue to work. [Run the BitNet example](BITNET.md)

[2.2.0](https://github.com/e2llm/trollm/releases/tag/v2.2.0) adds direct Perfetto export to Android and the Linux
desktop. The two web applications also gain the Android mascot and a choice
of system, light or dark theme. Check the release page for the downloadable
build matching your platform. [Record a trace](PERFETTO.md)

[2.3.0](https://github.com/e2llm/trollm/releases/tag/v2.3.0) adds a browser
[Flow Editor](FLOW-EDITOR.md), active
personal revisions, an offline Android timeline and browser visualization
for [Perfetto traces](PERFETTO.md). Personal bundles use existing v1 reader
contracts. Library revision selection and the Android timeline require the
updated app.

[2.4.0](https://github.com/e2llm/trollm/releases/tag/v2.4.0) brings the personal text-flow editor and full Perfetto viewer into
the Android APK. Start with a copy, review and try its revision on the phone,
and inspect a stopped recording locally. Optional **Send to phone** pairing
lets an owner retrieve published revisions from a personal installation.
Single-flow mode allows the owner to leave remote tools disabled while
running local steps. The release retains the v1 flow formats and ordinary
app identity.
[Make a copy](FLOW-EDITOR.md) · [Open a trace](PERFETTO.md) · [Pair a phone](PERSONAL-PAIRING.md)

**2.4.1** opens the run, workers and **System** groups in the packaged
[Perfetto viewer](PERFETTO.md) for trollm recordings. Turning the phone
keeps the live viewer, selection, zoom and any groups you folded. Closing
and reopening the recording starts a fresh view. Existing recordings work
without conversion.

**2.5.0** adds an offline Android language picker, a model
warning and explicit answer reports, safer sign-in cancellation and the
[Summary-30 phone benchmark](SUMMARY-BENCHMARK-ANDROID.md). Android
updates must preserve the installed app's signing identity or provide
an authorized signing history. Keep each released checksum and certificate
record with the release it describes.

**2.6.0** uses Android code 96. It combines the planned maintenance
changes with the v1 source packer, local paired tests, Desktop replay,
explicit tool discovery checks and Android text file intake. Existing
bundles still use v1. The additional portable test formats have their own
versions. The Android benchmark keeps its v2 measurement format.
No separate 2.5.3 is planned. A build number in source identifies a
candidate until the signed release and its checksums are available.

**2.5.2** uses Android code 95. It combines the held patch work and
[phone contributions](SUMMARY-BENCHMARK-ANDROID.md#contribute-to-bench).
There is no separately released 2.5.1. Code 94 results retain their
[v1 format](../schemas/summary-measurements.v1.schema.json). A new 95
campaign records [v2](../schemas/summary-measurements.v2.schema.json)
hardware details at measurement time. An update preserves old results.
Start a new campaign for the new build. The benchmark workload is unchanged.

## App, website and manual versions

From 2.5.2, open **Settings → About trollm**. In 2.4 and 2.5.0,
choose **Manage flows → About trollm**. This shows the installed
app version, its update code, build type, source revision, embedded editor
and Perfetto version. **Copy build details** copies the build identity for
a report. The APK's displayed version identifies that app build.

The public website has an independent **Website** version in its footer.
For example, Website 1.2.0 shipped with the Android 2.4.0 manual.
Each manual identifies the product version it documents. Camp's browser
editor has its own release identity. Website changes and APK releases
can be published on separate schedules. Use the
release notes, app version and source revision together when comparing
phone behavior with a manual or browser tool.

## Android release uploads

Download these three files from the same Android release.

| File | Use |
| --- | --- |
| `app-release.apk` | Install or update **trollm**. The APK includes the third-party notices and their manifest. |
| `build-info.json` | Match the APK with its source revision, package, update code, backend, ABIs and signing certificate. |
| `SHA256SUMS` | Verify the downloaded APK and build identity. |

The ordinary Android application ID is `com.trollm.app`. Compatible
updates use a higher update code and the same signing certificate or
an authorized successor with a signed history. Follow the
installation guide to check the checksum and certificate before installing.
[Verify the download](INSTALL-ANDROID.md#verify-the-download) · [Read the APK notices](INSTALL-ANDROID.md#read-the-apk-notices)

## Publishing an update

- Give each new product release or candidate its own version. Increase the
  Android update code for every newly distributed APK, including a prerelease.
  Check the highest code already distributed for that application ID first.
  The ordinary releases 2.1.1, 2.2.0 and 2.3.0 used codes 89, 90 and 91.
  Android 2.4.0 used code 92. The 2.4.1 release used code 93. Version 2.5.0
  uses code 94. Its [direct APK](INSTALL-ANDROID.md#choose-your-apk)
  carries the signing history needed to update older installations.
- Keep the ordinary application ID. Check the active certificate, signed
  rotation history where applicable and package manifest. Test both a
  direct upgrade with saved runs and an upgrade that skips a release.
- Tag the exact published source with an annotated release tag. Keep
  published tags and release files immutable. Ship a correction as a new
  release with new checksums. A documentation update on the default
  branch leaves the old downloads and versioned manuals intact.

## Match source and images

Use the annotated `vMAJOR.MINOR.PATCH` tag named in the release notes. For
containers, copy the digest for each component from those notes to run the
same bytes later. The viewer’s `:latest` and the desktop’s `:preview` tags
follow their published channels. A source-only change can appear on the
default branch between releases.
[Flow Review image](../apps/flow-review/deploy/README.md) · [Desktop image](../apps/desktop/README.md)

When building from source, Rust and Android read the product version from
`[workspace.package].version` in `Cargo.toml`. Android also uses the integer
`[workspace.metadata.android].version-code` for updates. When preparing a release, update
both values, refresh the workspace crate versions in `Cargo.lock` and
review the dependency diff. Check both files from the repository root.

```sh
python3 scripts/release_version.py --check
```

Flow format identifiers and model checksums have separate lifetimes.
For example, the two historical Amazon runs identify the particular APK,
flow bundle and model files used at the time.
[Amazon run evidence](../examples/run-342/README.md)
