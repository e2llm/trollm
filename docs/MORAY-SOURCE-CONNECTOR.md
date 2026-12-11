# Use Moray as a flow source

Use **Manage flows → Moray source** when your organization supplies a flow
through a compatible Moray publication service. For a bundle you already
have on the phone, use **Manage flows → Import flow file**. Both paths use
trollm’s bundle checks and local executor.
[Install a flow](INSTALL-ANDROID.md#first-run) · [Flow bundle format](../flows/README.md)

## Machine installation and currentness

Ask the service administrator for a publication assigned to this installation.
The source screen displays the installation ID. A machine provisioned for
that ID authenticates to the configured HTTPS publication API and issuer.
The source identity is separate from an E2LLM browser sign-in, a flow’s MCP
tool grants and its model settings. Keep source credentials out of bundles,
reports and issue attachments.

In the source screen, select the publication ID and tap **Install selected
publication**. The app checks the assigned owner, availability, expiry and
compatible consumer revision. It verifies the archive size and hash, reads
the descriptor again to detect changes during download, then validates the
manifest and its files. If the publication has been revoked or changed,
request a current publication from the source.
[Android source client](../apps/android/app/src/main/java/com/trollm/app/MoraySource.kt) · [Native bundle reader](../crates/trollm-uniffi/src/bundle.rs)

## Match a run to what was installed

| Identity | What its SHA-256 covers |
| --- | --- |
| `flowSha256` | The exact entry-flow file. |
| `installationSha256` | The manifest bytes identifying the bundle members and their hashes. |
| `archiveSha256` | The complete downloaded tar, including its container representation. |

A fresh source run rechecks its entitlement and descriptor before starting.
Resume uses the original installation, dependencies and run association.
An unavailable original stays unavailable. Downloading a more recent flow
gives you a separate version to start. An uncertain tool write retains its
normal recovery restrictions.
[Runtime and recovery](ARCHITECTURE-ANDROID.md) · [Run evidence](RUN-EVIDENCE.md)

## Send a progress report

After the worker stops, open its **Moray native report** and choose **Retain
native observations**. Review the retained observation, then choose **Send
or retry retained report**. A retry sends those saved bytes using the same
source identity. It makes no model or tool call.

The report ties observed native progress to the original run, attempt and
publication. A received report can show which steps finished on the device.
Independent evidence is still needed to establish a remote business result,
such as the contents of a cart. The report’s external outcome remains
`unknown` where the connector has no such check.
[Report implementation](../crates/trollm-uniffi/src/source_report.rs)

## Declared inputs and collections

The declared-text source supports a bounded, single-field text flow. Admission
checks the original and normalized input against the installed setup. The
original is retained for explicit continuation and reporting. The supported
shape has one coder task, a successful end and no tools or subflows.

The optional collection-member builder produces pinned members from supplied
source evidence. Preparing members alone does not grant authority to start
a collection or send an effect. Selected tools require the matching installed
owner, input and native preparation. Operations with an unresolved effect
stay fenced. See the collection guide for the builder, its schema IDs and
the requirements that an integration must meet.
[Collection-member contracts](NATIVE-COLLECTION-MEMBERS.md) · [Upstream attributions](../THIRD_PARTY_NOTICES.md)
