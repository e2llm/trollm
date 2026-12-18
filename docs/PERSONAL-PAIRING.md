# Send a personal flow to your phone

The Android 2.4 personal workspace connection lets an owner retrieve published
revisions from a personal installation. It uses a separate project-scoped
pairing. Ordinary flow files, the on-device editor, installed copies and run
history work independently of the connection.

## Pair the phone

1. In a configured HTTPS personal installation, open your flow in the browser
   editor. Choose **Try it → Send to phone**, enter the owner key and choose
   **Review project → Publish revision → Create invitation → Copy invitation**.
   The owner key remains in memory while the dialog is open. Invitations expire
   after at most five minutes. For device management, use **Paired phones**
   from the editor home.
2. In the Android library, choose **Manage flows → Send to phone**. Paste the
   invitation and select **Review invitation**.
3. Check the HTTPS address and project identity. If a private server certificate
   is specified, compare its exact SHA-256 fingerprint and the host with the
   server owner through a trusted local channel. Select **Approve pairing**
   after checking the identity. For regular HTTPS, Android checks the
   certificate chain and hostname and requires the approved public key
   fingerprint. For a private certificate, trust applies only to this
   connection and requires that exact certificate, a valid lifetime and a
   matching hostname. The invitation identifies this workspace instance.
   Check its identity and fingerprint through a trusted channel.

Pairing codes and device authorizations are sensitive. The invitation is used
once, and the phone stores the project-scoped bearer in separate Android
Keystore-backed encrypted storage. The workspace cannot start or resume a run
on the phone. This connection does not share model files, input, answers,
recordings, logs, MCP credentials or managed source credentials.

## Review and install a publication

Select **Check for revisions**. The latest publication and the available earlier
versions have distinct installation digests, including siblings that may display
the same version number. Select **Review latest revision** for the head, or
**Review this revision** for an earlier publication. The phone checks the archive
length and digest, reads the bundle using its native reader, and displays the
candidate's instructions, model, permissions and exact installation identity.
The revision you edited can differ from the previous server publication,
for example when two people edited the same copy. Android compares with
the revision you edited if it is installed. Otherwise it can compare with
the active local revision. Check the displayed revision and digest.

Select **Install and open setup** to commit the reviewed revision. The phone
rechecks the service authorization and selected descriptor before installation.
If the head has advanced while reviewing the latest publication, refresh and
review again. An earlier explicitly selected revision can still be installed.
The first personal copy becomes active. For later revisions, select **Make
active** from the library revision list when you want to change the default used
for incoming shared text. A repeated install of the same verified revision
reuses the existing copy.

The normal native setup screen opens for the installed revision. Supply the
input, review model requirements, and choose **Start** when ready. Downloading
and verifying an absent model is still part of normal setup. Prior results
remain associated with their original revision in History.

## Disconnect or recover

Choose **Disconnect** in Send to phone. Pending operations are cancelled,
local authorization is cleared, and the phone requests server revocation. If the
server is unavailable or its identity has changed, the phone still clears its
local authorization. Match the twelve-character **Device** identifier shown on the phone
to the entry under **Paired phones** and revoke that grant when the
server is reachable. If the phone cannot save the removal, retry on
that device too. Existing installed revisions and history remain available offline.

Changing the service address, owner, approved public key or private
certificate invalidates grants and invites. Pair again after verifying the
new identity. A certificate renewal under the same approved public key can
keep the system-trusted connection. A stale review, interrupted
transfer or cancelled review can be restarted by choosing a publication again.
If the local encrypted authorization cannot be read, the screen offers clearing
that personal pairing; revoke the old authorization in the workspace before
pairing again. The app stores no browser sign-in material for this connection.

This feature is optional for a personal self-hosted installation. The ordinary
Android file import and local editor remain available. The public website alone
does not provide access to the phone.
