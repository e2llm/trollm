package com.trollm.app.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import com.trollm.app.PersonalDescriptor
import com.trollm.app.PersonalFailure
import com.trollm.app.PersonalGrant
import com.trollm.app.PersonalGrantStore
import com.trollm.app.PersonalHttps
import com.trollm.app.PersonalInvitation
import com.trollm.app.PersonalOperation
import com.trollm.app.PersonalProject
import com.trollm.app.PersonalReviewIdentity
import com.trollm.app.PersonalWorkspace
import com.trollm.app.catchingOperation
import java.time.Instant
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.EmptyCoroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import uniffi.trollm_uniffi.FlowInfo
import uniffi.trollm_uniffi.PersonalBundlePins
import uniffi.trollm_uniffi.PersonalBundleReview
import uniffi.trollm_uniffi.TrollmRuntime

private data class WorkspaceReview(val identity: PersonalReviewIdentity, val native: PersonalBundleReview)

private fun personalFailureMessage(failure: Throwable): String = when ((failure as? PersonalFailure)?.reason) {
    "INVITATION_EXPIRED", "HTTP_400" -> "This invitation is invalid or has expired. Create a new invitation in your workspace."
    "HTTP_401", "HTTP_403", "GRANT_CHANGED" -> "This workspace no longer authorizes the selected operation. Disconnect and pair again with the owner."
    "HTTP_404" -> "The workspace, publication or personal endpoint is unavailable. Check the server and refresh."
    "HTTP_429" -> "The invitation was rate limited. Wait or obtain a new invitation from your workspace."
    "SERVER_CERTIFICATE_REJECTED", "SERVER_IDENTITY_CHANGED", "SERVER_TLS_REJECTED" ->
        "The server identity could not be verified. Check it through your trusted channel, then disconnect and pair again if it has changed."
    "HEAD_CHANGED" -> "A newer revision is available. Refresh the list and review the revision you want."
    "PUBLICATION_CHANGED" -> "The publication differs from the reviewed descriptor. Refresh and review again."
    "LOCAL_PAIRING_WRITE_FAILED" -> "The local authorization could not be saved. Check the connection state before pairing again."
    "LOCAL_PAIRING_CLEAR_FAILED" -> "The local authorization could not be removed durably. Retry Disconnect. Retrieval is blocked while removal is pending."
    "OPERATION_CANCELLED" -> "The operation was cancelled."
    "CONNECTION_UNAVAILABLE", "CONNECTION_TIMED_OUT" -> "Could not reach the workspace. Check its HTTPS connection and try again."
    else -> "The workspace operation could not be verified. Your installed revisions remain available."
}

@Composable
internal fun PersonalWorkspaceScreen(runtime: TrollmRuntime, onOpen: (FlowInfo, String) -> Unit, onBack: () -> Unit) {
    val context = LocalContext.current.applicationContext
    val scope = rememberCoroutineScope()
    val live = remember { AtomicBoolean(true) }
    val currentOperation = remember { AtomicReference<PersonalOperation?>(null) }
    val approvalHandle = remember { AtomicReference<String?>(null) }
    var workspace by remember { mutableStateOf<PersonalWorkspace?>(null) }
    var storageFailed by remember { mutableStateOf(false) }
    var pendingRemoval by remember { mutableStateOf(false) }
    var grant by remember { mutableStateOf<PersonalGrant?>(null) }
    var invitationText by remember { mutableStateOf("") }
    var invitation by remember { mutableStateOf<PersonalInvitation?>(null) }
    var project by remember { mutableStateOf<PersonalProject?>(null) }
    var review by remember { mutableStateOf<WorkspaceReview?>(null) }
    var reviewError by remember { mutableStateOf<String?>(null) }
    var operationLabel by remember { mutableStateOf<String?>(null) }
    var message by remember { mutableStateOf<String?>(null) }
    var disconnectDialog by remember { mutableStateOf(false) }
    var storageDialog by remember { mutableStateOf(false) }
    val busy = operationLabel != null

    fun cancelReview() {
        approvalHandle.getAndSet(null)?.let { handle ->
            // The native handle is unique. Cleanup runs even when this composition has gone away.
            Dispatchers.IO.dispatch(EmptyCoroutineContext, Runnable { catchingOperation { runtime.cancelPersonalBundle(handle) } })
        }
    }
    fun stopOperation(): PersonalOperation? {
        val stopped = currentOperation.getAndSet(null)
        stopped?.cancel()
        cancelReview()
        operationLabel = null
        review = null
        return stopped
    }
    fun cleanupPairing(stopped: PersonalOperation?) {
        val client = workspace
        if (stopped != null && stopped.pairingGeneration != null && client != null) {
            Dispatchers.IO.dispatch(EmptyCoroutineContext, Runnable { catchingOperation { client.cancelPairing(stopped) } })
        }
    }
    DisposableEffect(Unit) {
        onDispose {
            live.set(false)
            val stopped = currentOperation.getAndSet(null)
            stopped?.cancel()
            cleanupPairing(stopped)
            cancelReview()
        }
    }
    fun close() {
        if (operationLabel !in setOf("Disconnecting…", "Cancelling pairing…")) {
            cleanupPairing(stopOperation())
            onBack()
        }
    }
    BackHandler { close() }

    suspend fun loadStore() {
        catchingOperation {
            withContext(Dispatchers.IO) {
                val client = PersonalWorkspace(PersonalGrantStore(context), PersonalHttps())
                Triple(client, client.paired(), client.requiresRemoval())
            }
        }.onSuccess { (client, authorization, removal) ->
            workspace = client
            grant = authorization
            pendingRemoval = removal
            if (removal) project = null
            storageFailed = false
        }.onFailure { storageFailed = true }
    }
    LaunchedEffect(Unit) { loadStore() }

    fun <T> perform(label: String, work: (PersonalOperation) -> T, done: (T) -> Unit, failed: (Throwable) -> Unit = { message = personalFailureMessage(it) }) {
        if (operationLabel != null) return
        val op = PersonalOperation()
        currentOperation.set(op)
        operationLabel = label
        message = null
        scope.launch {
            try {
                val result = withContext(Dispatchers.IO + NonCancellable) { work(op) }
                if (live.get() && currentOperation.compareAndSet(op, null)) {
                    operationLabel = null
                    done(result)
                }
            } catch (cancelled: CancellationException) { throw cancelled }
            catch (error: Throwable) {
                if (live.get() && currentOperation.compareAndSet(op, null)) {
                    operationLabel = null
                    failed(error)
                }
            }
        }
    }

    fun cancelWork() {
        val stopped = stopOperation()
        val client = workspace
        if (stopped != null && stopped.pairingGeneration != null && client != null) {
            perform("Cancelling pairing…", { client.cancelPairing(stopped) to client.paired() }, { (revoked, retained) ->
                grant = retained
                pendingRemoval = false
                val device = stopped.pairingDevice?.take(12).orEmpty()
                message = if (revoked) "Pairing cancelled. Check Device $device in Paired phones if the invitation had been redeemed."
                    else "Local authorization removed. Revoke Device $device in your workspace."
            }, { error ->
                message = personalFailureMessage(error)
                scope.launch { loadStore() }
            })
        } else message = "Operation cancelled."
    }

    fun pull(selected: PersonalDescriptor, latest: Boolean) {
        val client = workspace ?: return
        val authorization = grant ?: return
        if (pendingRemoval) return
        perform("Downloading and reviewing the selected revision…", { op ->
            val transfer = client.pull(authorization.generation, selected, latest, op)
            client.stage(transfer.identity, op) {
                val parent = selected.authoredBase?.takeIf { pin -> runtime.personalRevisions().any {
                    it.flowId == selected.projectId && it.installationSha256 == pin
                } }
                val pins = PersonalBundlePins(archiveSha256 = selected.archiveSha256,
                    installationSha256 = selected.revision, flowSha256 = selected.flowSha256)
                val native = runtime.reviewPersonalBundle(transfer.bytes, pins, parent, transfer.identity.context)
                approvalHandle.set(native.approvalHandle)
                try {
                    op.requireLive()
                    check(live.get() && currentOperation.get() === op)
                    val candidate = JSONObject(native.candidateJson)
                    check(native.pins == pins && native.flowId == selected.projectId &&
                        native.flowVersion.toLong() == selected.version && candidate.getJSONObject("settings").getString("title") == selected.title)
                    WorkspaceReview(transfer.identity, native)
                } catch (failure: Throwable) {
                    cancelReview()
                    throw failure
                }
            }
        }, { reviewed -> reviewError = null; review = reviewed })
    }

    invitation?.let { invite ->
        AlertDialog(
            onDismissRequest = { invitation = null },
            title = { Text("Pair this phone") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text("Instance ${invite.identity.origin}")
                    Text("Project ${invite.projectId}", style = MaterialTheme.typography.bodySmall)
                    Text("Instance ID ${invite.identity.instanceId.take(12)}", style = MaterialTheme.typography.bodySmall)
                    invite.identity.certificateSha256?.let { pin ->
                        Text("Private server certificate SHA-256")
                        SelectionContainer { Text(pin) }
                        Text("Compare the exact certificate fingerprint and address with your workspace through a trusted local channel. Approve only when they match.")
                    } ?: run {
                        Text("TLS public key SHA-256")
                        SelectionContainer { Text(checkNotNull(invite.identity.publicKeySha256)) }
                        Text("Android verifies the HTTPS certificate and hostname and checks this public key. Compare the address and fingerprint through a trusted channel before approving.")
                    }
                    Text("Pairing grants this phone permission to retrieve published revisions from this project. Choose and approve each installation on the phone.")
                }
            },
            confirmButton = { TextButton(onClick = {
                invitation = null
                val client = workspace ?: return@TextButton
                perform("Pairing with workspace…", { op -> client.pair(invite, op) }, { paired ->
                    grant = paired
                    pendingRemoval = false
                    project = null
                    message = "Phone paired. Check for published revisions when you are ready."
                }, { error ->
                    message = personalFailureMessage(error)
                    scope.launch { loadStore() }
                })
            }) { Text("Approve pairing") } },
            dismissButton = { TextButton(onClick = { invitation = null }) { Text("Cancel") } },
        )
    }

    review?.let { pending ->
        val selected = pending.identity.descriptor
        PersonalCandidateReviewDialog(pending.native, busy, reviewError, onApprove = {
            val client = workspace ?: return@PersonalCandidateReviewDialog
            perform("Rechecking authorized publication…", { op ->
                client.confirm(pending.identity, op) {
                    val installed = runtime.confirmPersonalBundle(pending.native.approvalHandle, pending.native.pins, pending.identity.context)
                    check(installed.flowSha256 == selected.flowSha256 && installed.installationSha256 == selected.revision &&
                        installed.archiveSha256 == selected.archiveSha256 && installed.flowId == selected.projectId && installed.flowVersion.toLong() == selected.version)
                    approvalHandle.compareAndSet(pending.native.approvalHandle, null)
                    FlowInfo(sha256 = installed.flowSha256, id = installed.flowId, version = installed.flowVersion)
                }
            }, { installed -> review = null; onOpen(installed, selected.revision) }, { error ->
                cancelReview()
                reviewError = personalFailureMessage(error) + " Review the revision again before installing."
            })
        }, onCancel = { cancelReview(); review = null; reviewError = null },
            contextText = buildString {
                append("Published by ${grant?.identity?.origin.orEmpty()} · ${if (pending.identity.latest) "Latest when selected" else "Selected earlier revision"}")
                selected.authoredBase?.let { append("\nPublished authored base ${it.take(12)}") }
                if (selected.parent != selected.authoredBase) selected.parent?.let { append("\nPublished after ${it.take(12)}") }
            },
            cancelLabel = "Cancel review", busyLabel = "Rechecking the grant and publication…",
            publication = true, authoredBase = selected.authoredBase)
    }

    if (disconnectDialog) AlertDialog(
        onDismissRequest = { disconnectDialog = false },
        title = { Text("Disconnect this phone?") },
        text = { Text("This stops pending transfers and removes the phone's authorization. The phone will try to revoke the grant on the workspace. Installed revisions and run history remain usable.") },
        confirmButton = { TextButton(onClick = {
            disconnectDialog = false
            val client = workspace ?: return@TextButton
            val authorization = grant ?: return@TextButton
            stopOperation()
            perform("Disconnecting…", { op -> client.disconnect(authorization.generation, op) }, { revoked ->
                grant = null
                pendingRemoval = false
                project = null
                message = if (revoked) "Disconnected. Your installed flows still work on this phone."
                    else "Local authorization removed. The server could not confirm revocation. Revoke Device ${authorization.deviceId.take(12)} in your workspace when it is available."
            }, { error ->
                message = personalFailureMessage(error)
                project = null
                scope.launch { loadStore() }
            })
        }) { Text("Disconnect") } },
        dismissButton = { TextButton(onClick = { disconnectDialog = false }) { Text("Stay paired") } },
    )
    if (storageDialog) AlertDialog(
        onDismissRequest = { storageDialog = false },
        title = { Text("Clear unreadable personal authorization?") },
        text = { Text("The phone cannot read its pairing. Clear only the local personal workspace storage. Revoke the old phone from the workspace before pairing again.") },
        confirmButton = { TextButton(onClick = {
            storageDialog = false
            scope.launch {
                catchingOperation { withContext(Dispatchers.IO) { PersonalGrantStore.removeDamaged(context) } }
                    .onSuccess { loadStore() }
                    .onFailure { message = "The local authorization could not be cleared." }
            }
        }) { Text("Clear pairing") } },
        dismissButton = { TextButton(onClick = { storageDialog = false }) { Text("Cancel") } },
    )

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)) {
        ScreenHeader("Send to phone", onBack = if (operationLabel in setOf("Disconnecting…", "Cancelling pairing…")) null else ::close)
        when {
            storageFailed -> ContentCard {
                Text("Personal authorization storage is unavailable.", color = MaterialTheme.colorScheme.error)
                SecondaryAction("Clear local pairing…", destructive = true, onClick = { storageDialog = true })
            }
            workspace == null -> Text("Reading local authorization…")
            grant == null -> ContentCard {
                SectionHeading("Pair a personal workspace")
                Text("Create a one-use invitation in your self-hosted workspace, then paste its invitation JSON below. The phone retrieves revisions only when you ask.")
                OutlinedTextField(invitationText, { if (it.length <= 4096) invitationText = it },
                    label = { Text("Invitation JSON") }, modifier = Modifier.fillMaxWidth(), enabled = !busy,
                    visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                    minLines = 2, maxLines = 4)
                PrimaryAction("Review invitation", enabled = !busy && invitationText.isNotBlank(), onClick = {
                    catchingOperation { PersonalInvitation.parse(invitationText, Instant.now().epochSecond) }
                        .onSuccess { invite -> invitationText = ""; invitation = invite; message = null }
                        .onFailure { message = if (it is PersonalFailure) personalFailureMessage(it) else "Paste the complete invitation JSON from your personal workspace." }
                })
            }
            else -> {
                val connected = checkNotNull(grant)
                ContentCard {
                    SectionHeading("Paired workspace")
                    Text(connected.identity.origin, style = MaterialTheme.typography.titleMedium)
                    Text("Project ${connected.projectId}", style = MaterialTheme.typography.bodySmall)
                    Text("Device ${connected.deviceId.take(12)} · Instance ${connected.identity.instanceId.take(12)}", style = MaterialTheme.typography.bodySmall)
                    if (pendingRemoval) Text("Local authorization removal needs a retry. Retrieve after disconnecting and pairing again.", color = MaterialTheme.colorScheme.error)
                    connected.identity.certificateSha256?.let { pin ->
                        Text("Approved certificate SHA-256", style = MaterialTheme.typography.bodySmall)
                        SelectionContainer { Text(pin, style = MaterialTheme.typography.bodySmall) }
                    } ?: run {
                        Text("Approved TLS public key SHA-256", style = MaterialTheme.typography.bodySmall)
                        SelectionContainer { Text(checkNotNull(connected.identity.publicKeySha256), style = MaterialTheme.typography.bodySmall) }
                    }
                    PrimaryAction("Check for revisions", enabled = !pendingRemoval && !busy && review == null, onClick = {
                        val client = checkNotNull(workspace)
                        perform("Checking published revisions…", { op -> client.project(connected.generation, op) }, { listing -> project = listing })
                    })
                    SecondaryAction("Disconnect…", enabled = operationLabel != "Disconnecting…" && review == null,
                        destructive = true, onClick = { disconnectDialog = true })
                }
                project?.takeUnless { pendingRemoval }?.let { listing ->
                    ContentCard {
                        SectionHeading("Latest publication")
                        PublishedRevision(listing.head)
                        PrimaryAction("Review latest revision", enabled = !busy && review == null, onClick = { pull(listing.head, latest = true) })
                    }
                    val history = listing.revisions.filter { it.revision != listing.head.revision }
                    if (history.isNotEmpty()) {
                        SectionHeading("Earlier published revisions")
                        for (entry in history) ContentCard {
                            PublishedRevision(entry)
                            SecondaryAction("Review this revision", enabled = !busy && review == null, onClick = { pull(entry, latest = false) })
                        }
                    }
                }
            }
        }
        operationLabel?.let { label ->
            Text(label)
            if (label !in setOf("Disconnecting…", "Cancelling pairing…") && review == null) SecondaryAction("Cancel operation", onClick = ::cancelWork)
        }
        message?.let { Text(it) }
    }
}

@Composable
private fun PublishedRevision(revision: PersonalDescriptor) {
    Text(revision.title, style = MaterialTheme.typography.titleMedium)
    Text("Version ${revision.version} · ${revision.revision.take(12)}")
    revision.authoredBase?.let { Text("Edited from ${it.take(12)}", style = MaterialTheme.typography.bodySmall) }
    if (revision.parent != revision.authoredBase) revision.parent?.let {
        Text("Published after ${it.take(12)}", style = MaterialTheme.typography.bodySmall)
    }
}
