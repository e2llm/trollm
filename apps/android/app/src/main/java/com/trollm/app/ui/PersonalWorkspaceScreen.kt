package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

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
import androidx.compose.ui.text.style.TextDirection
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

private fun personalFailureMessage(failure: Throwable): NativeMessage = when ((failure as? PersonalFailure)?.reason) {
    "INVITATION_EXPIRED", "HTTP_400" -> nativeMessage(R.string.this_invitation_is_invalid_or_has_expired, english = "This invitation is invalid or has expired. Create a new invitation in your workspace.")
    "HTTP_401", "HTTP_403", "GRANT_CHANGED" -> nativeMessage(R.string.this_workspace_no_longer_authorizes_the_selected, english = "This workspace no longer authorizes the selected operation. Disconnect and pair again with the owner.")
    "HTTP_404" -> nativeMessage(R.string.the_workspace_publication_or_personal_endpoint_is, english = "The workspace, publication or personal endpoint is unavailable. Check the server and refresh.")
    "HTTP_429" -> nativeMessage(R.string.the_invitation_was_rate_limited_wait_or, english = "The invitation was rate limited. Wait or obtain a new invitation from your workspace.")
    "SERVER_CERTIFICATE_REJECTED", "SERVER_IDENTITY_CHANGED", "SERVER_TLS_REJECTED" ->
        nativeMessage(R.string.the_server_identity_could_not_be_verified, english = "The server identity could not be verified. Check it through your trusted channel, then disconnect and pair again if it has changed.")
    "HEAD_CHANGED" -> nativeMessage(R.string.a_newer_revision_is_available_refresh_the, english = "A newer revision is available. Refresh the list and review the revision you want.")
    "PUBLICATION_CHANGED" -> nativeMessage(R.string.the_publication_differs_from_the_reviewed_descriptor, english = "The publication differs from the reviewed descriptor. Refresh and review again.")
    "LOCAL_PAIRING_WRITE_FAILED" -> nativeMessage(R.string.the_local_authorization_could_not_be_saved, english = "The local authorization could not be saved. Check the connection state before pairing again.")
    "LOCAL_PAIRING_CLEAR_FAILED" -> nativeMessage(R.string.the_local_authorization_could_not_be_removed, english = "The local authorization could not be removed durably. Retry Disconnect. Retrieval is blocked while removal is pending.")
    "OPERATION_CANCELLED" -> nativeMessage(R.string.the_operation_was_cancelled, english = "The operation was cancelled.")
    "CONNECTION_UNAVAILABLE", "CONNECTION_TIMED_OUT" -> nativeMessage(R.string.could_not_reach_the_workspace_check_its, english = "Could not reach the workspace. Check its HTTPS connection and try again.")
    else -> nativeMessage(R.string.the_workspace_operation_could_not_be_verified, english = "The workspace operation could not be verified. Your installed revisions remain available.")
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
    var reviewError by remember { mutableStateOf<NativeMessage?>(null) }
    var operationLabel by remember { mutableStateOf<Int?>(null) }
    var message by remember { mutableStateOf<NativeMessage?>(null) }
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
        if (operationLabel !in setOf(R.string.disconnecting, R.string.cancelling_pairing)) {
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

    fun <T> perform(@androidx.annotation.StringRes label: Int, work: (PersonalOperation) -> T, done: (T) -> Unit, failed: (Throwable) -> Unit = { message = personalFailureMessage(it) }) {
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
            perform(R.string.cancelling_pairing, { client.cancelPairing(stopped) to client.paired() }, { (revoked, retained) ->
                grant = retained
                pendingRemoval = false
                val device = stopped.pairingDevice?.take(12).orEmpty()
                message = if (revoked) nativeMessage(R.string.pairing_cancelled_check_device_value_in_paired, device)
                    else nativeMessage(R.string.local_authorization_removed_revoke_device_value_in, device)
            }, { error ->
                message = personalFailureMessage(error)
                scope.launch { loadStore() }
            })
        } else message = nativeMessage(R.string.operation_cancelled)
    }

    fun pull(selected: PersonalDescriptor, latest: Boolean) {
        val client = workspace ?: return
        val authorization = grant ?: return
        if (pendingRemoval) return
        perform(R.string.downloading_and_reviewing_the_selected_revision, { op ->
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
            title = { Text(nativeString(R.string.pair_this_phone)) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(nativeString(R.string.instance_value, invite.identity.origin))
                    Text(nativeString(R.string.project_value, invite.projectId), style = MaterialTheme.typography.bodySmall)
                    Text(nativeString(R.string.instance_id_value, invite.identity.instanceId.take(12)), style = MaterialTheme.typography.bodySmall)
                    invite.identity.certificateSha256?.let { pin ->
                        Text(nativeString(R.string.private_server_certificate_sha_256))
                        SelectionContainer { Text(pin) }
                        Text(nativeString(R.string.compare_the_exact_certificate_fingerprint_and_address))
                    } ?: run {
                        Text(nativeString(R.string.tls_public_key_sha_256))
                        SelectionContainer { Text(checkNotNull(invite.identity.publicKeySha256)) }
                        Text(nativeString(R.string.android_verifies_the_https_certificate_and_hostname))
                    }
                    Text(nativeString(R.string.pairing_grants_this_phone_permission_to_retrieve))
                }
            },
            confirmButton = { TextButton(onClick = {
                invitation = null
                val client = workspace ?: return@TextButton
                perform(R.string.pairing_with_workspace, { op -> client.pair(invite, op) }, { paired ->
                    grant = paired
                    pendingRemoval = false
                    project = null
                    message = nativeMessage(R.string.phone_paired_check_for_published_revisions_when)
                }, { error ->
                    message = personalFailureMessage(error)
                    scope.launch { loadStore() }
                })
            }) { Text(nativeString(R.string.approve_pairing)) } },
            dismissButton = { TextButton(onClick = { invitation = null }) { Text(nativeString(R.string.cancel)) } },
        )
    }

    review?.let { pending ->
        val selected = pending.identity.descriptor
        PersonalCandidateReviewDialog(pending.native, busy, reviewError?.let { it.text() + nativeString(R.string.review_the_revision_again_before_installing) }, onApprove = {
            val client = workspace ?: return@PersonalCandidateReviewDialog
            perform(R.string.rechecking_authorized_publication, { op ->
                client.confirm(pending.identity, op) {
                    val installed = runtime.confirmPersonalBundle(pending.native.approvalHandle, pending.native.pins, pending.identity.context)
                    check(installed.flowSha256 == selected.flowSha256 && installed.installationSha256 == selected.revision &&
                        installed.archiveSha256 == selected.archiveSha256 && installed.flowId == selected.projectId && installed.flowVersion.toLong() == selected.version)
                    approvalHandle.compareAndSet(pending.native.approvalHandle, null)
                    FlowInfo(sha256 = installed.flowSha256, id = installed.flowId, version = installed.flowVersion)
                }
            }, { installed -> review = null; onOpen(installed, selected.revision) }, { error ->
                cancelReview()
                reviewError = personalFailureMessage(error)
            })
        }, onCancel = { cancelReview(); review = null; reviewError = null },
            contextText = buildString {
                append(nativeString(R.string.published_by_value_value, grant?.identity?.origin.orEmpty(), if (pending.identity.latest) nativeString(R.string.latest_when_selected) else nativeString(R.string.selected_earlier_revision)))
                selected.authoredBase?.let { append(nativeString(R.string.published_authored_base_value, it.take(12))) }
                if (selected.parent != selected.authoredBase) selected.parent?.let { append(nativeString(R.string.published_after_value, it.take(12))) }
            },
            cancelLabel = nativeString(R.string.cancel_review), busyLabel = nativeString(R.string.rechecking_the_grant_and_publication),
            publication = true, authoredBase = selected.authoredBase)
    }

    if (disconnectDialog) AlertDialog(
        onDismissRequest = { disconnectDialog = false },
        title = { Text(nativeString(R.string.disconnect_this_phone)) },
        text = { Text(nativeString(R.string.this_stops_pending_transfers_and_removes_the)) },
        confirmButton = { TextButton(onClick = {
            disconnectDialog = false
            val client = workspace ?: return@TextButton
            val authorization = grant ?: return@TextButton
            stopOperation()
            perform(R.string.disconnecting, { op -> client.disconnect(authorization.generation, op) }, { revoked ->
                grant = null
                pendingRemoval = false
                project = null
                message = if (revoked) nativeMessage(R.string.disconnected_your_installed_flows_still_work_on)
                    else nativeMessage(R.string.local_authorization_removed_the_server_could_not, authorization.deviceId.take(12))
            }, { error ->
                message = personalFailureMessage(error)
                project = null
                scope.launch { loadStore() }
            })
        }) { Text(nativeString(R.string.disconnect)) } },
        dismissButton = { TextButton(onClick = { disconnectDialog = false }) { Text(nativeString(R.string.stay_paired)) } },
    )
    if (storageDialog) AlertDialog(
        onDismissRequest = { storageDialog = false },
        title = { Text(nativeString(R.string.clear_unreadable_personal_authorization)) },
        text = { Text(nativeString(R.string.the_phone_cannot_read_its_pairing_clear)) },
        confirmButton = { TextButton(onClick = {
            storageDialog = false
            scope.launch {
                catchingOperation { withContext(Dispatchers.IO) { PersonalGrantStore.removeDamaged(context) } }
                    .onSuccess { loadStore() }
                    .onFailure { message = nativeMessage(R.string.the_local_authorization_could_not_be_cleared) }
            }
        }) { Text(nativeString(R.string.clear_pairing)) } },
        dismissButton = { TextButton(onClick = { storageDialog = false }) { Text(nativeString(R.string.cancel)) } },
    )

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 20.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)) {
        ScreenHeader(nativeString(R.string.send_to_phone), onBack = if (operationLabel in setOf(R.string.disconnecting, R.string.cancelling_pairing)) null else ::close)
        when {
            storageFailed -> ContentCard {
                Text(nativeString(R.string.personal_authorization_storage_is_unavailable), color = MaterialTheme.colorScheme.error)
                SecondaryAction(nativeString(R.string.clear_local_pairing), destructive = true, onClick = { storageDialog = true })
            }
            workspace == null -> Text(nativeString(R.string.reading_local_authorization))
            grant == null -> ContentCard {
                SectionHeading(nativeString(R.string.pair_a_personal_workspace))
                Text(nativeString(R.string.create_a_one_use_invitation_in_your))
                OutlinedTextField(invitationText, { if (it.length <= 4096) invitationText = it },
                    label = { Text(nativeString(R.string.invitation_json)) }, modifier = Modifier.fillMaxWidth(), enabled = !busy,
                    visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                    minLines = 2, maxLines = 4)
                PrimaryAction(nativeString(R.string.review_invitation), enabled = !busy && invitationText.isNotBlank(), onClick = {
                    catchingOperation { PersonalInvitation.parse(invitationText, Instant.now().epochSecond) }
                        .onSuccess { invite -> invitationText = ""; invitation = invite; message = null }
                        .onFailure { message = if (it is PersonalFailure) personalFailureMessage(it) else nativeMessage(R.string.paste_the_complete_invitation_json_from_your) }
                })
            }
            else -> {
                val connected = checkNotNull(grant)
                ContentCard {
                    SectionHeading(nativeString(R.string.paired_workspace))
                    Text(connected.identity.origin, style = MaterialTheme.typography.titleMedium.copy(textDirection = TextDirection.Ltr))
                    Text(nativeString(R.string.project_value, connected.projectId), style = MaterialTheme.typography.bodySmall)
                    Text(nativeString(R.string.device_value_instance_value, connected.deviceId.take(12), connected.identity.instanceId.take(12)), style = MaterialTheme.typography.bodySmall)
                    if (pendingRemoval) Text(nativeString(R.string.local_authorization_removal_needs_a_retry_retrieve), color = MaterialTheme.colorScheme.error)
                    connected.identity.certificateSha256?.let { pin ->
                        Text(nativeString(R.string.approved_certificate_sha_256), style = MaterialTheme.typography.bodySmall)
                        SelectionContainer { Text(pin, style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr)) }
                    } ?: run {
                        Text(nativeString(R.string.approved_tls_public_key_sha_256), style = MaterialTheme.typography.bodySmall)
                        SelectionContainer { Text(checkNotNull(connected.identity.publicKeySha256), style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr)) }
                    }
                    PrimaryAction(nativeString(R.string.check_for_revisions), enabled = !pendingRemoval && !busy && review == null, onClick = {
                        val client = checkNotNull(workspace)
                        perform(R.string.checking_published_revisions, { op -> client.project(connected.generation, op) }, { listing -> project = listing })
                    })
                    SecondaryAction(nativeString(R.string.disconnect_f1142), enabled = operationLabel != R.string.disconnecting && review == null,
                        destructive = true, onClick = { disconnectDialog = true })
                }
                project?.takeUnless { pendingRemoval }?.let { listing ->
                    ContentCard {
                        SectionHeading(nativeString(R.string.latest_publication))
                        PublishedRevision(listing.head)
                        PrimaryAction(nativeString(R.string.review_latest_revision), enabled = !busy && review == null, onClick = { pull(listing.head, latest = true) })
                    }
                    val history = listing.revisions.filter { it.revision != listing.head.revision }
                    if (history.isNotEmpty()) {
                        SectionHeading(nativeString(R.string.earlier_published_revisions))
                        for (entry in history) ContentCard {
                            PublishedRevision(entry)
                            SecondaryAction(nativeString(R.string.review_this_revision), enabled = !busy && review == null, onClick = { pull(entry, latest = false) })
                        }
                    }
                }
            }
        }
        operationLabel?.let { label ->
            Text(nativeString(label))
            if (label !in setOf(R.string.disconnecting, R.string.cancelling_pairing) && review == null) SecondaryAction(nativeString(R.string.cancel_operation), onClick = ::cancelWork)
        }
        message?.let { Text(it.text()) }
    }
}

@Composable
private fun PublishedRevision(revision: PersonalDescriptor) {
    Text(revision.title, style = MaterialTheme.typography.titleMedium)
    Text(nativeString(R.string.version_value_value, revision.version, revision.revision.take(12)))
    revision.authoredBase?.let { Text(nativeString(R.string.edited_from_value, it.take(12)), style = MaterialTheme.typography.bodySmall) }
    if (revision.parent != revision.authoredBase) revision.parent?.let {
        Text(nativeString(R.string.published_after_value_0b8f0, it.take(12)), style = MaterialTheme.typography.bodySmall)
    }
}
