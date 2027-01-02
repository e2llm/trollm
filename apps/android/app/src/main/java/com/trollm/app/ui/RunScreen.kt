package com.trollm.app.ui

import android.Manifest
import android.os.SystemClock
import android.content.ClipData
import android.content.Intent
import android.content.Context
import android.text.format.DateFormat
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.mapSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.core.app.NotificationManagerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.trollm.app.ModelCheckSelection
import com.trollm.app.BuildConfig
import com.trollm.app.R
import com.trollm.app.BundledStarter
import com.trollm.app.DeviceDiagnostics
import com.trollm.app.FlowSetup
import com.trollm.app.FlowSharing
import com.trollm.app.ShareDraft
import com.trollm.app.ShareDraftStore
import com.trollm.app.NotePicker
import com.trollm.app.NoteSlot
import com.trollm.app.ShareTarget
import com.trollm.app.noteMapping
import com.trollm.app.RunTemporaryStorage
import com.trollm.app.openFlowResultChooser
import com.trollm.app.RunCommand
import com.trollm.app.RunService
import com.trollm.app.RunStartPhase
import com.trollm.app.RunStartRequest
import com.trollm.app.RunStartViewModel
import com.trollm.app.StarterFlows
import com.trollm.app.StatusTone
import com.trollm.app.StructuredInput
import com.trollm.app.TechnicalEvents
import com.trollm.app.UiError
import com.trollm.app.UiOperation
import com.trollm.app.catchingOperation
import com.trollm.app.operationError
import com.trollm.app.showRemoteMutationWarning
import com.trollm.app.UnconfirmedForeground
import com.trollm.app.personalFlowId
import com.trollm.app.ForegroundReadGate
import com.trollm.app.needsOwnershipPoll
import com.trollm.app.presentRun
import com.trollm.app.runFailureRecovery
import com.trollm.app.runCommandControls
import com.trollm.app.localizedUiError
import com.trollm.app.nativeString
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import java.util.Date
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import uniffi.trollm_uniffi.ForegroundWorkerState
import uniffi.trollm_uniffi.ForegroundWorkerStatus
import uniffi.trollm_uniffi.DiagnosticArchiveBudget
import uniffi.trollm_uniffi.DiagnosticLevel
import uniffi.trollm_uniffi.FlowInfo
import uniffi.trollm_uniffi.RunPhaseApi
import uniffi.trollm_uniffi.RunStatusInfo
import uniffi.trollm_uniffi.RunSummaryInfo
import uniffi.trollm_uniffi.TrollmRuntime

internal fun verifiedAndroidStartInstallation(installation: String?, personalFlow: Boolean, exactRequired: Boolean): String? =
    if (personalFlow) checkNotNull(installation) else installation.takeIf { exactRequired }

@Composable
internal fun RunScreen(
    runtime: TrollmRuntime,
    flow: FlowInfo?,
    existingRunId: String?,
    onRunStarted: (String) -> Unit,
    onBack: () -> Unit,
    runScreenKey: String,
    runStartViewModel: RunStartViewModel,
    sourceInstallation: String? = null,
    sourceAssociation: String? = null,
    personalInstallation: String? = null,
    sharedDraft: ShareDraft? = null,
    registerNoteEditor: (NoteSlot) -> Unit = {},
    notePicker: NotePicker? = null,
    onPickNote: ((android.net.Uri, ShareTarget) -> Unit)? = null,
    operatorInstallation: String? = null,
    operatorShare: Boolean = false,
    operatorRemoteAllowed: Boolean? = null,
    onStartAnother: (() -> Unit)? = null,
    onOpenConnection: (String, String) -> Unit = { _, _ -> },
    onFrozenReplay: ((ModelCheckSelection) -> Unit)? = null,
    onCapturedReplay: (String, ULong) -> Unit,
    onEditRevision: ((String, String) -> Unit)? = null,
) {
    val context = LocalContext.current
    val operatorMode = operatorInstallation != null
    val startRecord by runStartViewModel.record.collectAsState()
    val startPhase = startRecord?.takeIf { it.screenKey == runScreenKey }?.phase
    val started = startPhase as? RunStartPhase.Started
    val unconfirmed = startPhase as? RunStartPhase.Unconfirmed
    val reportedStart = (startRecord?.phase as? RunStartPhase.Started)?.result
    val notifyRunStarted by rememberUpdatedState(onRunStarted)
    LaunchedEffect(runScreenKey, existingRunId, started) {
        if (existingRunId == null && started != null && !started.acknowledged) {
            notifyRunStarted(started.result.runId)
        }
    }
    val (notificationsEnabled, prepareNotifications) = rememberRunNotifications()

    if (existingRunId != null) {
        SavedRunScreen(
            runtime, existingRunId, flow, sourceInstallation,
            reportedStart?.takeIf { it.runId == existingRunId }?.warning,
            notificationsEnabled, prepareNotifications, onBack,
            onCapturedReplay = { onCapturedReplay(existingRunId, it) },
            operatorMode = operatorMode,
            operatorShare = operatorShare,
            operatorRemoteAllowed = operatorRemoteAllowed,
            onStartAnother = onStartAnother,
            onEditRevision = onEditRevision.takeUnless { operatorMode },
        )
        return
    }
    if (flow == null) return
    val personalFlow = sourceInstallation == null && personalFlowId(flow.id)

    var userInput by rememberSaveable(flow.sha256, sourceInstallation) {
        mutableStateOf(sharedDraft?.takeIf { it.input == "\$text" }?.value.orEmpty())
    }
    val valuesSaver = remember { mapSaver<Map<String, String>>(
        save = { it }, restore = { saved -> saved.mapValues { it.value as? String ?: "" } },
    ) }
    var structuredValues by rememberSaveable(flow.sha256, sourceInstallation, stateSaver = valuesSaver) {
        mutableStateOf(sharedDraft?.takeUnless { it.input == "\$text" }
            ?.let { mapOf(it.input to it.value) }.orEmpty())
    }
    var inputEdited by rememberSaveable(flow.sha256, sourceInstallation) { mutableStateOf(sharedDraft != null) }
    var inputAttempted by rememberSaveable(flow.sha256, sourceInstallation) { mutableStateOf(false) }
    val starting = startPhase == RunStartPhase.Pending || (started != null && !started.acknowledged)
    // Keep the requesting destination present while the activity owner records the UUID.
    BackHandler(enabled = starting) {}
    var setup by remember(flow.sha256, sourceInstallation) { mutableStateOf<FlowSetup?>(null) }
    var shareItems by remember(sharedDraft) { mutableStateOf<List<ShareDraftStore.Item>?>(null) }
    var shareFilesFailed by remember(sharedDraft) { mutableStateOf(false) }
    var flowInstallation by remember(sharedDraft, flow.sha256, personalInstallation) { mutableStateOf(operatorInstallation ?: sharedDraft?.installation) }
    LaunchedEffect(sharedDraft?.filesId) {
        if (sharedDraft?.filesId != null) {
            catchingOperation { withContext(Dispatchers.IO) { ShareDraftStore.inspect(context, sharedDraft) } }
                .onSuccess { shareItems = it }.onFailure { shareFilesFailed = true }
        }
    }
    var remoteTools by remember(flow.sha256, sourceInstallation) { mutableStateOf(false) }
    var hasRecordableTools by remember(flow.sha256, sourceInstallation) { mutableStateOf(false) }
    var setupChecked by remember(flow.sha256, sourceInstallation) { mutableStateOf(false) }
    var error by remember(flow.sha256, sourceInstallation) { mutableStateOf<UiError?>(null) }
    val cachedStarter = if (sourceInstallation == null) StarterFlows.verifiedKind(flow.sha256) else null
    var stock by remember(flow.sha256, sourceInstallation) { mutableStateOf(cachedStarter) }
    var stockChecked by remember(flow.sha256, sourceInstallation) {
        mutableStateOf(sourceInstallation != null || cachedStarter != null)
    }
    val starter = stock
    var hasDeclaredModelSlots by remember(flow.sha256, sourceInstallation) { mutableStateOf<Boolean?>(null) }

    LaunchedEffect(runtime, flow.sha256, sourceInstallation) {
        if (sourceInstallation == null && !stockChecked) {
            stock = catchingOperation {
                StarterFlows.resolveKind(context.applicationContext, runtime, flow.sha256)
            }.getOrNull()
            stockChecked = true
        }
    }
    LaunchedEffect(runtime, flow.sha256, sourceInstallation, personalInstallation) {
        catchingOperation {
            withContext(Dispatchers.IO) {
                val json = if (sourceInstallation == null) runtime.flowSetup(flow.sha256)
                    else runtime.sourceBundleSetup(sourceInstallation)
                val parsed = json?.let(FlowSetup::parse)
                val tools = !operatorMode && sourceInstallation == null && runtime.flowHasRecordableTools(flow.sha256)
                val identity = if (sourceInstallation == null &&
                    (personalFlow || personalInstallation != null || parsed?.sharing != null ||
                        !parsed?.connections.isNullOrEmpty() || tools || operatorInstallation != null)) {
                    runtime.flowInstallationSha256(flow.sha256).also { exact ->
                        val expected = listOfNotNull(operatorInstallation, sharedDraft?.installation, personalInstallation)
                        check(expected.all { it == exact }) {
                            nativeString(R.string.the_prepared_input_belongs_to_a_different)
                        }
                    }
                } else null
                val remote = identity != null && parsed?.noteMapping() != null && runtime.flowUsesRemoteTools(flow.sha256)
                Triple(Triple(parsed, tools, identity), runtime.flowHasDeclaredModelSlots(flow.sha256, sourceInstallation), remote)
            }
        }.onSuccess { (details, withModels, remote) ->
            remoteTools = remote
            val (descriptor, tools, identity) = details
            hasDeclaredModelSlots = withModels
            setup = descriptor
            hasRecordableTools = tools
            flowInstallation = identity
            setupChecked = true
        }.onFailure { error = operationError(UiOperation.LOAD_SETUP, it) }
    }

    val descriptor = setup
    val withModelWarning = rememberModelWarning()
    val captureCeiling = if (setupChecked) diagnosticCaptureCeiling(descriptor?.diagnosticCapture) else null
    val fields = descriptor?.inputFields.orEmpty()
    var diagnosticLevel by remember(runScreenKey) { mutableStateOf(DiagnosticLevel.OFF) }
    var diagnosticBudget by remember(runScreenKey) { mutableStateOf(DiagnosticArchiveBudget.COMPACT) }
    var recordToolCalls by remember(runScreenKey) { mutableStateOf(false) }
    val toolRecordingAvailable = hasRecordableTools && flowInstallation != null
    val ownerBusy = when (val otherPhase = startRecord?.takeUnless { it.screenKey == runScreenKey }?.phase) {
        RunStartPhase.Pending -> true
        is RunStartPhase.Started -> !otherPhase.acknowledged
        else -> false
    }
    val focusers = remember(fields) { fields.associate { it.key to FocusRequester() } }
    val fieldErrors = if (inputAttempted) StructuredInput.errors(fields, structuredValues) else emptyMap()
    val startRun: (String?) -> Unit = startRun@{ submittedConfiguration ->
        if (starting || ownerBusy || unconfirmed != null) return@startRun
        if (personalFlow && (!setupChecked || flowInstallation == null)) {
            error = localizedUiError(R.string.the_personal_revision_could_not_be_verified, "The personal revision could not be verified. Reopen its installed revision before starting.")
            return@startRun
        }
        if (sharedDraft?.filesId != null && shareItems == null) {
            error = localizedUiError(R.string.the_shared_files_are_unavailable_share_them, "The shared files are unavailable. Share them again to start.")
            return@startRun
        }
        inputAttempted = true
        val validation = StructuredInput.errors(fields, structuredValues)
        if (validation.isNotEmpty()) {
            error = null
            focusers[validation.keys.first()]?.requestFocus()
            return@startRun
        }
        val submittedInput = try {
            StructuredInput.serialize(fields, structuredValues, userInput)
        } catch (failure: IllegalArgumentException) {
            error = operationError(UiOperation.PREPARE_INPUT, failure)
            return@startRun
        } catch (failure: Exception) {
            error = operationError(UiOperation.PREPARE_INPUT, failure)
            return@startRun
        }
        val declaredSource: Boolean
        val originalInput = try {
            declaredSource = sourceInstallation != null && JSONObject(checkNotNull(sourceAssociation))
                .getJSONObject("descriptor").getJSONObject("source").opt("origin") == "DECLARED"
            if (declaredSource) StructuredInput.serializeOriginal(fields, structuredValues) else submittedInput
        } catch (failure: Exception) {
            error = operationError(UiOperation.PREPARE_INPUT, failure)
            return@startRun
        }
        error = null
        val request = RunStartRequest(
            flowSha = flow.sha256,
            sourceInstallation = sourceInstallation,
            sourceAssociation = sourceAssociation,
            submittedInput = submittedInput,
            originalInput = originalInput,
            configuration = submittedConfiguration,
            declaredSource = declaredSource,
            diagnosticLevel = if (operatorMode) DiagnosticLevel.OFF else minOf(diagnosticLevel, captureCeiling ?: DiagnosticLevel.OFF),
            diagnosticBudget = diagnosticBudget,
            verifiedInstallation = verifiedAndroidStartInstallation(flowInstallation, personalFlow,
                operatorMode || sharedDraft != null || descriptor?.sharing != null || recordToolCalls),
            shareDraftId = sharedDraft?.filesId,
            operatorAttempt = if (operatorMode) runScreenKey.removePrefix("flow:") else null,
            operatorRemoteAllowed = operatorRemoteAllowed,
            recordToolCalls = toolRecordingAvailable && recordToolCalls,
        )
        val submit: () -> Unit = {
            if (runStartViewModel.start(runScreenKey, context.applicationContext, runtime, request)) {
                prepareNotifications()
            }
        }
        if (hasDeclaredModelSlots == false) submit() else withModelWarning(submit)
    }
    val startModelCheck: (ModelCheckSelection) -> Unit = { model ->
        if (!operatorMode && BuildConfig.DIAGNOSTIC && !starting && !ownerBusy && unconfirmed == null) {
            error = null
            val request = RunStartRequest(
                flowSha = flow.sha256,
                sourceInstallation = null,
                sourceAssociation = null,
                submittedInput = "",
                originalInput = "",
                configuration = null,
                declaredSource = false,
                modelCheck = model,
            )
            withModelWarning {
                if (runStartViewModel.start(runScreenKey, context.applicationContext, runtime, request)) {
                    prepareNotifications()
                }
            }
        }
    }
    // Only this installed revision can receive a note. Reuse the open draft
    // so replacing one field never resets sibling fields or file leases.
    val receiver = remember(descriptor, flowInstallation, onPickNote != null, remoteTools, operatorRemoteAllowed) {
        descriptor?.noteMapping()?.takeIf { onPickNote != null && flowInstallation != null }?.let {
            ShareTarget(flow, descriptor, it, installation = flowInstallation,
                usesRemote = remoteTools && operatorRemoteAllowed != false)
        }
    }
    val editable = !starting && !ownerBusy && unconfirmed == null
    val setupFinished = setupChecked || error != null
    DisposableEffect(receiver, editable, setupFinished) {
        registerNoteEditor(NoteSlot.forDraft(receiver, editable, setupFinished) { input, value ->
            if (input == "\$text") userInput = value
            else structuredValues = structuredValues + (input to value)
            inputEdited = true
            inputAttempted = false
            error = null
        })
        onDispose { registerNoteEditor(NoteSlot.Waiting) }
    }
    val filePicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val launched = notePicker?.finish(runScreenKey)
        if (uri != null) {
            // Setup may still be reloading after recreation. The view model has the
            // exact original pin. A fresh process has none and must ask for a new pick.
            if (launched != null && onPickNote != null) {
                onPickNote(uri, launched)
            } else {
                error = localizedUiError(R.string.note_revision,
                    "This flow has changed. Reopen it and select the file again.")
            }
        }
    }

    val form: @Composable ColumnScope.() -> Unit = {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (fields.isEmpty()) {
                OutlinedTextField(
                    value = userInput,
                    textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Content),
                    onValueChange = { userInput = it; inputEdited = true },
                    enabled = !starting,
                    label = { Text(descriptor?.inputLabel ?: nativeString(R.string.input)) },
                    placeholder = { descriptor?.inputPlaceholder?.let { Text(it) } },
                    minLines = 4,
                    modifier = Modifier.fillMaxWidth(),
                )
            } else {
                fields.forEach { field ->
                    val fieldError = fieldErrors[field.key]
                    if (field.kind == "attachment") {
                        SectionHeading(field.label)
                        val items = shareItems
                        if (items != null) {
                            items.forEach { item ->
                                Text(nativeString(R.string.value_value_bytes, item.mimeType, item.size))
                                SelectionContainer { Text("SHA-256 ${item.sha256}", style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr)) }
                            }
                        } else {
                            Text(fieldError ?: when {
                                shareFilesFailed -> nativeString(R.string.shared_files_are_unavailable_share_them_again)
                                sharedDraft?.filesId != null -> nativeString(R.string.checking_shared_files)
                                else -> nativeString(R.string.share_files_from_another_app_to_fill)
                            })
                        }
                        return@forEach
                    }
                    val isUrl = field.kind == "url"
                    OutlinedTextField(
                        value = structuredValues[field.key].orEmpty(),
                        textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = if (isUrl) TextDirection.Ltr else TextDirection.Content),
                        onValueChange = {
                            structuredValues = structuredValues + (field.key to it)
                            inputEdited = true
                        },
                        enabled = !starting,
                        label = { Text(field.label) },
                        placeholder = { field.placeholder?.let { Text(it) } },
                        isError = fieldError != null,
                        supportingText = {
                            val need = if (field.required) nativeString(R.string.required) else nativeString(R.string.optional)
                            Text(fieldError ?: if (isUrl) nativeString(R.string.value_http_or_https_url, need) else need)
                        },
                        singleLine = isUrl,
                        keyboardOptions = KeyboardOptions(keyboardType = if (isUrl) KeyboardType.Uri else KeyboardType.Text),
                        modifier = Modifier.fillMaxWidth().focusRequester(focusers.getValue(field.key)),
                    )
                }
            }
            if (receiver != null && notePicker != null) {
                SecondaryAction(nativeString(R.string.note_pick), enabled = editable, onClick = {
                    notePicker.begin(runScreenKey, receiver)
                    runCatching { filePicker.launch(arrayOf("text/plain")) }.onFailure {
                        notePicker.finish(runScreenKey)
                        error = localizedUiError(R.string.note_access,
                            "Could not read this file. Select it again and allow read access.")
                    }
                })
                Text(nativeString(R.string.note_source), style = MaterialTheme.typography.bodySmall)
            }
            if (!inputEdited && (starter == BundledStarter.TEXT_SUMMARY || starter == BundledStarter.CHECK_TOTAL)) {
                SecondaryAction(nativeString(R.string.use_editable_example), enabled = !starting, onClick = {
                    if (starter == BundledStarter.TEXT_SUMMARY) {
                        userInput = "The library will open an hour later on Friday for staff training. Books can still be returned through the outside slot."
                    } else {
                        structuredValues = mapOf("text" to "Two items cost 39.99 and 40.10.", "budget" to "80")
                    }
                    inputEdited = true
                })
            }
            if (operatorMode && operatorRemoteAllowed == false) StatusPanel(
                nativeString(R.string.remote_tools_off),
                nativeString(R.string.local_steps_can_run_if_a_step),
                StatusTone.INFO,
            )
            if (!operatorMode) DiagnosticConsent(
                diagnosticLevel, diagnosticBudget, !starting,
                captureCeiling,
                onChange = { diagnosticLevel = it }, onBudgetChange = { diagnosticBudget = it },
            )
            if (toolRecordingAvailable) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(
                        checked = recordToolCalls,
                        onCheckedChange = { recordToolCalls = it },
                        enabled = !starting,
                    )
                    Column {
                        Text(nativeString(R.string.save_tool_calls_and_results))
                        Text(nativeString(R.string.keep_the_original_tool_arguments_and_results),
                            style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
            if (!notificationsEnabled && starting) NotificationNotice()
            (error ?: (startPhase as? RunStartPhase.NotDispatched)?.error)?.let {
                if (operatorMode) Text(it.displaySummary) else OperationError(it)
            }
        }
    }
    if (unconfirmed != null || ownerBusy) {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(24.dp),
        ) {
            ScreenHeader(descriptor?.title ?: flow.id, onBack = onBack.takeUnless { operatorMode }, icon = flowGlyph(starter))
            if (unconfirmed != null) {
                StatusPanel(
                    nativeString(R.string.start_could_not_be_confirmed),
                    if (operatorMode) nativeString(R.string.ask_the_owner_to_recover_the_previous)
                    else nativeString(R.string.a_run_may_already_have_started_check),
                    StatusTone.WARNING,
                    Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
            } else {
                StatusPanel(
                    nativeString(R.string.a_previous_start_request_is_still_being),
                    tone = StatusTone.INFO,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
            }
            if (!operatorMode) {
                PrimaryAction(nativeString(R.string.review_run_history), onClick = onBack)
                unconfirmed?.diagnostic?.let { TechnicalDetails(it) }
            }
        }
    } else if (descriptor != null && stockChecked) {
        FlowSetupScreen(
            runtime = runtime,
            installation = flowInstallation,
            pinned = descriptor,
            flow = flow,
            sourceInstallation = sourceInstallation,
            starter = starter,
            starting = starting,
            onStart = startRun,
            onModelCheck = startModelCheck,
            onFrozenReplay = onFrozenReplay.takeUnless { operatorMode },
            onBack = onBack.takeUnless { starting || operatorMode },
            onOpenConnection = { name, endpoint -> if (!starting) onOpenConnection(name, endpoint) },
            inputs = form,
            operatorMode = operatorMode,
            remoteAllowed = !operatorMode || operatorRemoteAllowed == true,
        )
    } else {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(24.dp),
        ) {
            ScreenHeader(descriptor?.title ?: flow.id, onBack = onBack.takeUnless { starting || operatorMode }, icon = flowGlyph(starter))
            // Wait for verified metadata before presenting the matching form and actions.
            if (setupChecked) form()
            when {
                starting -> StatusPanel(nativeString(R.string.starting_run), tone = StatusTone.INFO)
                setupChecked && stockChecked -> {
                    if (hasDeclaredModelSlots == false) {
                        StatusPanel(nativeString(R.string.no_model_files_required), tone = StatusTone.SUCCESS)
                    }
                    PrimaryAction(nativeString(R.string.start_run), onClick = { startRun(null) }, icon = R.drawable.ic_play)
                }
                error == null -> StatusPanel(nativeString(R.string.checking_flow_setup), tone = StatusTone.INFO)
                !setupChecked -> error?.let { OperationError(it) }
            }
            if (!operatorMode) TechnicalDetails {
                TechnicalField(nativeString(R.string.technical_flow_id), flow.id)
                TechnicalField(nativeString(R.string.technical_flow_sha256), flow.sha256)
            }
        }
    }
}

private data class RunIdentity(
    val summary: RunSummaryInfo?,
    val title: String?,
    val source: Boolean?,
    val diagnosticCeiling: DiagnosticLevel?,
    val modelCheck: Boolean,
    val hasModels: Boolean,
    val sharing: FlowSharing?,
    val personalInstallation: String?,
)

private data class PendingRunCommand(val command: RunCommand, val before: ULong)

private val pendingCommandSaver = mapSaver<PendingRunCommand?>(
    save = { pending -> pending?.let { mapOf("command" to it.command.name, "sequence" to it.before.toString()) }.orEmpty() },
    restore = { saved ->
        val command = RunCommand.entries.firstOrNull { it.name == saved["command"] }
        val sequence = (saved["sequence"] as? String)?.toULongOrNull()
        if (command != null && sequence != null) PendingRunCommand(command, sequence) else null
    },
)

@Composable
private fun SavedRunScreen(
    runtime: TrollmRuntime,
    runId: String,
    flow: FlowInfo?,
    sourceInstallation: String?,
    startedRunError: UiError?,
    notificationsEnabled: Boolean,
    prepareNotifications: () -> Unit,
    onBack: () -> Unit,
    onCapturedReplay: (ULong) -> Unit,
    operatorMode: Boolean,
    operatorShare: Boolean,
    operatorRemoteAllowed: Boolean?,
    onStartAnother: (() -> Unit)?,
    onEditRevision: ((String, String) -> Unit)?,
) {
    val context = LocalContext.current
    val clipboard = LocalClipboard.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()
    var identity by remember(runId) { mutableStateOf<RunIdentity?>(null) }
    val withModelWarning = rememberModelWarning()
    var observation by remember(runId) { mutableStateOf<RunStatusInfo?>(null) }
    var pollingError by remember(runId) { mutableStateOf<UiError?>(null) }
    var error by remember(runId) { mutableStateOf<UiError?>(null) }
    var eventLines by remember(runId) { mutableStateOf<List<EventDisplay>>(emptyList()) }
    var cursor by remember(runId) { mutableStateOf(0uL) }
    var olderEventsOmitted by remember(runId) { mutableStateOf(false) }
    var lastStep by remember(runId) { mutableStateOf<String?>(null) }
    var showTroubleshooting by rememberSaveable(runId) { mutableStateOf(false) }
    var showSourceReport by rememberSaveable(runId) { mutableStateOf(false) }
    var artifactPreview by remember(runId) { mutableStateOf<Pair<NativeMessage, String?>?>(null) }
    var checkingArtifact by remember(runId) { mutableStateOf(false) }
    var confirmCancel by remember(runId) { mutableStateOf(false) }
    var cancelGeneration by remember(runId) { mutableStateOf<ULong?>(null) }
    var independentWorker by remember(runId) { mutableStateOf<ForegroundWorkerStatus?>(null) }
    var independentCancel by remember(runId) { mutableStateOf<ULong?>(null) }
    var independentCancelSubmitting by remember(runId) { mutableStateOf(false) }
    var lastProgressMs by remember(runId) { mutableStateOf(SystemClock.elapsedRealtime()) }
    var progressStalled by remember(runId) { mutableStateOf(false) }
    var acceptedCommand by rememberSaveable(runId, stateSaver = pendingCommandSaver) {
        mutableStateOf<PendingRunCommand?>(null)
    }
    var submittingCommand by remember(runId) { mutableStateOf<PendingRunCommand?>(null) }
    var pollingGeneration by remember(runId) { mutableStateOf(0) }
    var resumeDiagnosticLevel by remember(runId) { mutableStateOf(DiagnosticLevel.OFF) }
    var resumeDiagnosticBudget by remember(runId) { mutableStateOf(DiagnosticArchiveBudget.COMPACT) }

    LaunchedEffect(runtime, runId, sourceInstallation, flow?.sha256) {
        identity = withContext(Dispatchers.IO) {
            val summary = catchingOperation { runtime.runSummary(runId) }.getOrNull()
            val isSource = catchingOperation { runtime.isSourceRun(runId) }.getOrNull()
            val modelCheck = if (BuildConfig.DIAGNOSTIC) catchingOperation {
                runtime.isHardwareModelCheckRun(runId)
            }.getOrDefault(false) else false
            val installation = if (isSource == true) sourceInstallation ?: catchingOperation {
                JSONObject(runtime.sourceRunAssociation(runId)).optJSONObject("installation")
                    ?.optString("installationSha256")?.takeIf(String::isNotBlank)
            }.getOrNull() else null
            val setup = catchingOperation {
                if (modelCheck) return@catchingOperation null
                val setupJson = if (installation != null) runtime.sourceBundleSetup(installation)
                    else runtime.flowSetup(checkNotNull(summary?.flowSha256 ?: flow?.sha256))
                setupJson?.let { FlowSetup.parse(it) }
            }
            RunIdentity(
                summary,
                setup.getOrNull()?.title,
                isSource,
                if (modelCheck) DiagnosticLevel.RECEIPTS else setup.map { diagnosticCaptureCeiling(it?.diagnosticCapture) }.getOrNull(),
                modelCheck,
                modelCheck || catchingOperation {
                    runtime.flowHasDeclaredModelSlots(checkNotNull(summary?.flowSha256 ?: flow?.sha256), installation)
                }.getOrDefault(true),
                setup.getOrNull()?.sharing,
                if (isSource == false && personalFlowId(summary?.flowId)) {
                    catchingOperation { runtime.androidRunInstallation(runId) }.getOrNull()
                } else null,
            )
        }
    }

    LaunchedEffect(runtime, runId, pollingGeneration, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            observation = null
            lastProgressMs = SystemClock.elapsedRealtime()
            progressStalled = false
            while (isActive) {
                val next = catchingOperation {
                    ForegroundReadGate.read(runId) {
                        withContext(Dispatchers.IO) { runtime.observeRun(runId, cursor) }
                    }
                }
                next.onSuccess { result ->
                    val incoming = result.events.map { event ->
                        if (event.eventType == "node_entered") {
                            val node = catchingOperation { JSONObject(event.json).opt("node") as? String }.getOrNull()
                            if (!node.isNullOrBlank()) lastStep = node
                        }
                        eventDisplay(event)
                    }
                    val retained = TechnicalEvents.append(eventLines, incoming) { event ->
                        event.numbered(englishOnly = true).toByteArray(Charsets.UTF_8).size
                    }
                    olderEventsOmitted = olderEventsOmitted || result.olderEventsOmitted ||
                        retained.size < eventLines.size + incoming.size
                    eventLines = retained
                    cursor = result.nextSeq
                    val status = result.status
                    val command = acceptedCommand
                    if (command != null &&
                        command.command.acknowledged(status.phase, status.workerActive, command.before, status.lastSeq)) {
                        acceptedCommand = null
                    }
                    observation = status
                    lastProgressMs = SystemClock.elapsedRealtime()
                    progressStalled = false
                    pollingError = null
                }.onFailure {
                    observation = null
                    pollingError = operationError(UiOperation.OBSERVE_RUN, it)
                }
                val result = next.getOrNull()
                if (result != null && !result.status.workerActive && !result.hasMore && acceptedCommand == null && submittingCommand == null) break
                delay(300)
            }
        }
    }

    // An unreadable or blocked evidence projection must not hide the worker
    // controls. This poll uses native ownership only and never resumes a run.
    val checkOwnership = needsOwnershipPoll(observation?.workerActive,
        acceptedCommand != null || submittingCommand != null, independentCancelSubmitting || independentCancel != null)
    LaunchedEffect(runtime, runId, lifecycle, checkOwnership) {
        if (!checkOwnership) {
            independentWorker = null
            progressStalled = false
            return@LaunchedEffect
        }
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (isActive) {
                val acceptedAtRead = acceptedCommand
                val independentAtRead = independentCancel
                independentWorker = catchingOperation {
                    withContext(Dispatchers.IO) { runtime.foregroundWorkerStatus(runId, false, null, false) }
                }.getOrNull()
                progressStalled = observation?.workerActive != false &&
                    SystemClock.elapsedRealtime() - lastProgressMs >= 5_000L
                val worker = independentWorker
                if (independentAtRead != null && independentAtRead == independentCancel &&
                    (worker?.state == ForegroundWorkerState.INACTIVE ||
                        worker?.generation?.let { it != independentAtRead } == true)) independentCancel = null
                if (acceptedAtRead != null && acceptedAtRead === acceptedCommand &&
                    submittingCommand == null && worker?.state == ForegroundWorkerState.INACTIVE) {
                    acceptedCommand = null
                }
                delay(1_000L)
            }
        }
    }
    val unconfirmedWorkers by UnconfirmedForeground.ids.collectAsStateWithLifecycle()
    val status = observation.takeUnless { progressStalled }
    val presentation = status?.let {
        presentRun(it.phase, it.workerActive, it.activity, remoteToolDenial = it.remoteToolDenial)
    }
    val pending = submittingCommand ?: acceptedCommand
    val availability = runCommandControls(
        submitting = submittingCommand?.command,
        accepted = acceptedCommand?.command,
        independentlyCancelling = independentCancelSubmitting || independentCancel != null,
        evidenceUnavailable = pollingError != null || progressStalled,
        worker = independentWorker,
    )
    val controlsReady = availability.regularReady
    val fallbackGeneration = availability.independentCancelGeneration
    val requestIndependentCancel: (ULong) -> Unit = requestIndependentCancel@{ generation ->
        if (fallbackGeneration != generation || submittingCommand != null || independentCancelSubmitting ||
            independentCancel != null) return@requestIndependentCancel
        independentCancelSubmitting = true
        error = null
        scope.launch {
            try {
                catchingOperation {
                    withContext(Dispatchers.IO) { runtime.cancelForegroundWorker(runId, generation) }
                }.onSuccess { state ->
                    when (state) {
                        ForegroundWorkerState.ACTIVE -> {
                            // Cancel supersedes a previously accepted Pause or
                            // Resume whose evidence acknowledgement was lost.
                            acceptedCommand = null
                            independentCancel = generation
                        }
                        ForegroundWorkerState.INACTIVE -> acceptedCommand = null
                        ForegroundWorkerState.STALE ->
                            error = localizedUiError(R.string.the_worker_changed_check_progress_and_choose, "The worker changed. Check progress and choose Cancel again.")
                        else -> error = localizedUiError(R.string.could_not_confirm_cancellation_request_check_the, "Could not confirm cancellation request. Check the worker and try again.")
                    }
                }.onFailure { error = operationError(UiOperation.CANCEL_RUN, it) }
            } finally {
                independentCancelSubmitting = false
            }
        }
    }
    val requestCommand: (RunCommand) -> Unit = requestCommand@{ command ->
        val latest = observation ?: return@requestCommand
        if (acceptedCommand != null || submittingCommand != null) return@requestCommand
        val current = presentRun(latest.phase, latest.workerActive, latest.activity,
            remoteToolDenial = latest.remoteToolDenial)
        val installed = identity
        val allowed = when (command) {
            RunCommand.PAUSE -> current.canPause
            RunCommand.CANCEL -> current.canCancel
            RunCommand.RESUME -> current.canResume &&
                resumeSetupReady(BuildConfig.DIAGNOSTIC, latest.workerActive, installed != null)
        }
        if (!allowed) return@requestCommand
        error = null
        val requested = PendingRunCommand(command, latest.lastSeq)
        submittingCommand = requested
        if (command == RunCommand.RESUME) prepareNotifications()
        val diagnostic = minOf(resumeDiagnosticLevel, installed?.diagnosticCeiling ?: DiagnosticLevel.OFF)
        val archiveBudget = resumeDiagnosticBudget
        scope.launch {
            var resumed = false
            val result = catchingOperation {
                withContext(Dispatchers.IO) {
                    when (command) {
                        RunCommand.PAUSE -> runtime.pause(runId)
                        RunCommand.CANCEL -> runtime.cancel(runId)
                        RunCommand.RESUME -> {
                            RunTemporaryStorage.sweep(context)
                            val generation = if (!latest.workerActive && installed?.source == false &&
                                diagnostic != DiagnosticLevel.OFF) {
                                runtime.resumeDiagnosticForegroundWithArchiveBudget(
                                    runId, diagnostic, DeviceDiagnostics.identity(context), archiveBudget,
                                )
                            } else runtime.resumeForeground(runId)
                            resumed = true
                            generation?.let { RunService.start(context.applicationContext, runId, it) }
                        }
                    }
                }
            }.onFailure {
                val operation = when (command) {
                    RunCommand.PAUSE -> UiOperation.PAUSE_RUN
                    RunCommand.CANCEL -> UiOperation.CANCEL_RUN
                    RunCommand.RESUME -> if (resumed) UiOperation.BACKGROUND_PROGRESS else UiOperation.RESUME_RUN
                }
                error = operationError(operation, it)
            }
            if (result.isSuccess || resumed) acceptedCommand = requested
            // An inactive observation loop may have stopped while the record was saved.
            if (resumed) {
                if (!latest.workerActive) {
                    resumeDiagnosticLevel = DiagnosticLevel.OFF
                    resumeDiagnosticBudget = DiagnosticArchiveBudget.COMPACT
                }
                observation = null
                pollingGeneration++
            }
            submittingCommand = null
        }
    }

    if (confirmCancel) {
        AlertDialog(
            onDismissRequest = { confirmCancel = false },
            title = { Text(nativeString(R.string.cancel_this_run)) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(nativeString(R.string.the_run_will_stop_at_its_next))
                    if (cancelGeneration != null && cancelGeneration != fallbackGeneration) {
                        Text(nativeString(R.string.worker_ownership_changed_or_progress_is_available))
                    }
                }
            },
            confirmButton = {
                TextButton(
                    enabled = if (cancelGeneration != null) cancelGeneration == fallbackGeneration
                        else controlsReady && presentation?.canCancel == true,
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                    onClick = {
                        confirmCancel = false
                        val generation = cancelGeneration
                        cancelGeneration = null
                        if (generation != null) requestIndependentCancel(generation)
                        else requestCommand(RunCommand.CANCEL)
                    },
                ) { Text(nativeString(R.string.cancel_run)) }
            },
            dismissButton = { TextButton(onClick = { confirmCancel = false }) { Text(nativeString(R.string.keep_run)) } },
        )
    }

    val summary = identity?.summary
    val flowSha = summary?.flowSha256 ?: flow?.sha256
    val flowId = summary?.flowId ?: flow?.id
    val title = if (identity?.modelCheck == true) nativeString(R.string.on_device_model_check)
        else identity?.title ?: flowId ?: nativeString(R.string.saved_run)
    val eligibleStockSha = flowSha?.takeIf { sourceInstallation == null && identity?.source == false }
    var verifiedStarter by remember(eligibleStockSha) {
        mutableStateOf(eligibleStockSha?.let(StarterFlows::verifiedKind))
    }
    LaunchedEffect(runtime, eligibleStockSha) {
        if (eligibleStockSha != null && verifiedStarter == null) {
            verifiedStarter = catchingOperation {
                StarterFlows.resolveKind(context.applicationContext, runtime, eligibleStockSha)
            }.getOrNull()
        }
    }
    val localStart = summary?.startedAtMs?.takeIf { it > 0uL && it <= Long.MAX_VALUE.toULong() }?.let {
        val date = Date(it.toLong())
        nativeString(R.string.started_value_at_value, DateFormat.getDateFormat(context).format(date), DateFormat.getTimeFormat(context).format(date))
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(24.dp),
    ) {
        ScreenHeader(
            title = title,
            onBack = onBack.takeUnless { operatorMode },
            subtitle = localStart,
            icon = R.drawable.ic_flow_graph,
        )

        if (operatorMode && operatorRemoteAllowed == false) Text(
            nativeString(R.string.remote_tools_off), style = MaterialTheme.typography.bodyMedium,
        )

        if (runId in unconfirmedWorkers) StatusPanel(
            nativeString(R.string.worker_stop_unconfirmed),
            nativeString(R.string.the_app_will_check_worker_ownership_before),
            StatusTone.WARNING,
        )
        val runIdentity = identity
        if (!operatorMode && presentation?.canResume == true &&
            status?.workerActive == false && runIdentity?.source == false) {
            DiagnosticConsent(
                resumeDiagnosticLevel, resumeDiagnosticBudget, controlsReady, runIdentity.diagnosticCeiling,
                onChange = { resumeDiagnosticLevel = it }, onBudgetChange = { resumeDiagnosticBudget = it },
            )
        }

        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            when {
                pollingError != null || progressStalled -> StatusPanel(
                    nativeString(R.string.progress_unavailable), nativeString(R.string.the_worker_may_still_be_active), StatusTone.WARNING,
                    Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    prominent = true,
                )
                presentation == null -> StatusPanel(
                    nativeString(R.string.checking_saved_progress), tone = StatusTone.INFO,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
                presentation.activityLabel != null -> {
                    StatusPanel(presentation.activityLabel, tone = StatusTone.INFO,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        prominent = true)
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }
                else -> StatusPanel(
                    presentation.label,
                    when (status?.phase) {
                        is RunPhaseApi.Succeeded -> nativeString(R.string.the_flow_s_completion_checks_passed)
                        else -> when {
                            status != null && !status.workerActive && (status.phase is RunPhaseApi.Running || status.phase is RunPhaseApi.Paused) ->
                                nativeString(R.string.restore_progress_using_the_saved_run)
                            status?.phase is RunPhaseApi.Paused -> (status?.phase as? RunPhaseApi.Paused)?.reason
                            else -> presentation.text.takeIf { it != presentation.label }
                        }
                    },
                    presentation.tone,
                    Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
            }
            pending?.let { Text(it.command.pendingText, style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
            if (presentation?.isTerminal != true && (presentation != null || lastStep != null)) {
                SectionHeading(nativeString(R.string.last_recorded_step), icon = R.drawable.ic_flow_graph)
                Text(
                    lastStep ?: if (olderEventsOmitted) nativeString(R.string.no_step_in_the_available_events) else nativeString(R.string.no_step_recorded_yet),
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
            if (presentation?.isTerminal == true) {
                val report = status?.finalReport
                if (identity?.modelCheck == false && report != null) {
                    Surface(shape = MaterialTheme.shapes.large, color = MaterialTheme.colorScheme.surface) {
                        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            SectionHeading(nativeString(R.string.answer), icon = R.drawable.ic_flow_text)
                            if (verifiedStarter != null) Text(nativeString(R.string.written_by_a_model), style = MaterialTheme.typography.bodySmall)
                            if (operatorMode) Text(report, style = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Content))
                            else SelectionContainer { Text(report, style = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Content)) }
                        }
                    }
                    if (!operatorMode) PrimaryAction(
                        nativeString(R.string.copy_answer),
                        icon = R.drawable.ic_copy,
                        onClick = { scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText(nativeString(R.string.answer), report))) } },
                    )
                    if (!operatorMode && identity?.hasModels == true) ReportAnswerAction(report)
                    if ((!operatorMode || operatorShare) && status?.phase is RunPhaseApi.Succeeded &&
                        identity?.sharing?.send?.any { it.artifact == null } == true) {
                        SecondaryAction(nativeString(R.string.share_result), icon = R.drawable.ic_share, onClick = {
                            val share = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, report)
                            catchingOperation {
                                require(report.length <= 200_000)
                                context.startActivity(Intent.createChooser(share, nativeString(R.string.share_result)))
                            }.onFailure { error = localizedUiError(R.string.could_not_open_android_sharing, "Could not open Android sharing.") }
                        })
                    }
                } else if (identity?.modelCheck != true && identity != null) {
                    Text(nativeString(R.string.this_run_has_no_answer), style = MaterialTheme.typography.bodyMedium)
                }
                if (status?.phase is RunPhaseApi.Succeeded && status.workerActive == false) {
                    identity?.sharing?.send.orEmpty().filter { it.artifact != null }.forEach { result ->
                        SecondaryAction(nativeString(R.string.view_value, result.artifact), enabled = !checkingArtifact, onClick = {
                            checkingArtifact = true
                            scope.launch {
                                catchingOperation {
                                    val bytes = withContext(Dispatchers.IO) {
                                        runtime.readShareArtifact(runId, checkNotNull(result.artifact), result.mimeType)
                                    }
                                    val heading = nativeMessage(R.string.value_value_value_bytes, result.artifact, result.mimeType, bytes.size)
                                    artifactPreview = heading to if (result.mimeType == "application/json" && bytes.size <= 16 * 1024) {
                                        bytes.toString(Charsets.UTF_8)
                                    } else null
                                }.onFailure { error = localizedUiError(R.string.the_declared_file_is_unavailable, "The declared file is unavailable.") }
                                checkingArtifact = false
                            }
                        })
                        if (!operatorMode || operatorShare) SecondaryAction(nativeString(R.string.share_value, result.artifact), icon = R.drawable.ic_share, onClick = {
                            scope.launch {
                                catchingOperation {
                                    withContext(Dispatchers.IO) {
                                        runtime.readShareArtifact(runId, checkNotNull(result.artifact), result.mimeType)
                                    }
                                    openFlowResultChooser(context, runId, result)
                                }.onFailure { error = localizedUiError(R.string.the_declared_file_is_unavailable_for_sharing, "The declared file is unavailable for sharing.") }
                            }
                        })
                    }
                    artifactPreview?.let { (heading, content) ->
                        Text(heading.text(), style = MaterialTheme.typography.bodyMedium)
                        content?.let { Text(it, style = MaterialTheme.typography.bodyMedium.copy(textDirection = TextDirection.Ltr)) }
                    }
                }
                if (!operatorMode && onEditRevision != null && status?.workerActive == false && controlsReady) {
                    val root = summary?.flowSha256
                    val pin = identity?.personalInstallation
                    if (root != null && pin != null) SecondaryAction(nativeString(R.string.edit_this_revision), onClick = { onEditRevision(root, pin) })
                }
                if (onStartAnother != null && status?.workerActive == false && controlsReady) {
                    PrimaryAction(nativeString(R.string.start_another), onClick = onStartAnother, icon = R.drawable.ic_play)
                }
                status?.remoteToolDenial?.let { denial ->
                    Text(nativeString(R.string.remote_tool_denied_explanation), style = MaterialTheme.typography.bodyMedium)
                    if (operatorMode) Text(denial.message, style = MaterialTheme.typography.bodySmall)
                    else TechnicalDetails(denial.message)
                }
                if (presentation.tone == StatusTone.ERROR && showRemoteMutationWarning(status?.remoteToolDenial)) {
                    runFailureRecovery(verifiedStarter)?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                }
            } else if (presentation != null) {
                if (presentation.canResume) {
                    PrimaryAction(nativeString(R.string.resume_saved_run), onClick = {
                        if (identity?.hasModels == false) requestCommand(RunCommand.RESUME)
                        else withModelWarning { requestCommand(RunCommand.RESUME) }
                    },
                        icon = R.drawable.ic_play,
                        enabled = controlsReady && resumeSetupReady(BuildConfig.DIAGNOSTIC, status?.workerActive == true, identity != null))
                }
                if (presentation.canPause) {
                    SecondaryAction(nativeString(R.string.pause_run), onClick = { requestCommand(RunCommand.PAUSE) }, enabled = controlsReady, icon = R.drawable.ic_pause)
                }
                if (presentation.canCancel) {
                    SecondaryAction(nativeString(R.string.cancel_run), onClick = {
                        cancelGeneration = null
                        confirmCancel = true
                    }, enabled = controlsReady, destructive = true, icon = R.drawable.ic_stop)
                }
                if (!operatorMode) Text(nativeString(R.string.you_can_leave_this_screen_and_reopen),
                    style = MaterialTheme.typography.bodyMedium)
            } else if (fallbackGeneration != null && (pollingError != null || progressStalled)) {
                Text(nativeString(R.string.progress_evidence_is_unavailable_a_remote_action))
                SecondaryAction(nativeString(R.string.cancel_run), onClick = {
                    cancelGeneration = fallbackGeneration
                    confirmCancel = true
                }, enabled = true, destructive = true, icon = R.drawable.ic_stop)
            }
            if (independentCancel != null || independentCancelSubmitting) {
                Text(nativeString(R.string.cancel_requested_waiting_for_the_worker_to))
            }
        }

        if (!operatorMode) {
            ToolRecordingPanel(runtime, runId, status != null && !status.workerActive &&
                (status.phase is RunPhaseApi.Succeeded || status.phase is RunPhaseApi.Failed))
            RunDiagnosticPanel(
                runtime, runId, status?.workerActive == true, status?.lastSeq,
                identity?.modelCheck == true, onCapturedReplay,
            )

            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                DisclosureRow(nativeString(R.string.troubleshooting), showTroubleshooting) { showTroubleshooting = !showTroubleshooting }
                if (showTroubleshooting) {
                    SelectionContainer {
                        Column {
                            TechnicalField(nativeString(R.string.technical_run_id), runId)
                            flowId?.let { TechnicalField(nativeString(R.string.technical_flow_id), it) }
                            flowSha?.let { TechnicalField(nativeString(R.string.technical_flow_sha256), it) }
                            lastStep?.let { TechnicalField(nativeString(R.string.last_recorded_step), it) }
                            presentation?.activityDetail?.let { TechnicalField(nativeString(R.string.technical_model_slot), it) }
                        }
                    }
                    presentation?.details?.let { details ->
                        SelectionContainer { Text(details, fontFamily = FontFamily.Monospace,
                            style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Content)) }
                    }
                    pollingError?.let { OperationError(it) }
                    SectionHeading(nativeString(R.string.activity_log), icon = R.drawable.ic_history)
                    if (olderEventsOmitted) Text(nativeString(R.string.this_view_omits_older_activity))
                    if (eventLines.isEmpty()) {
                        Text(nativeString(R.string.no_activity_recorded), style = MaterialTheme.typography.bodyMedium)
                    } else {
                        SecondaryAction(nativeString(R.string.jump_to_latest), onClick = {
                            val latest = eventLines.lastIndex
                            if (latest >= 0) scope.launch { listState.scrollToItem(latest) }
                        })
                        SecondaryAction(nativeString(R.string.copy_activity_log), onClick = {
                            val events = eventLines.joinToString("\n") { it.numbered(englishOnly = true) }
                            scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText("Activity log", events))) }
                        })
                        LazyColumn(
                            state = listState,
                            modifier = Modifier.fillMaxWidth().heightIn(max = 240.dp),
                        ) {
                            items(eventLines, key = { it.sequence.toString() }) { event ->
                                val line = event.numbered()
                                val style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Content)
                                if (line.any { it in '\u2066'..'\u2069' }) {
                                    // A native display line can contain isolation controls. Keep the
                                    // visible Copy action on the original technical representation.
                                    Row(verticalAlignment = Alignment.CenterVertically) {
                                        Text(line, modifier = Modifier.weight(1f), fontFamily = FontFamily.Monospace, style = style)
                                        TextButton(onClick = {
                                            scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText(
                                                "Activity log", event.numbered(englishOnly = true)))) }
                                        }) { Text(context.getString(android.R.string.copy)) }
                                    }
                                } else {
                                    SelectionContainer { Text(line, fontFamily = FontFamily.Monospace, style = style) }
                                }
                            }
                        }
                    }
                }
                if (identity?.source == true) {
                    DisclosureRow(nativeString(R.string.moray_native_report), showSourceReport) { showSourceReport = !showSourceReport }
                    if (showSourceReport) SourceRunReportPanel(runtime, runId, presentation?.canRetainSourceReport == true)
                }
            }

        }
        if (!notificationsEnabled && status?.workerActive == true) NotificationNotice()
        error?.let { if (operatorMode) Text(it.displaySummary) else OperationError(it) }
        startedRunError?.let { if (operatorMode) Text(it.displaySummary) else OperationError(it) }
    }
}

@Composable
internal fun rememberRunNotifications(): Pair<Boolean, () -> Unit> {
    val context = LocalContext.current
    val notificationPreferences = remember(context) { context.getSharedPreferences("run-notifications", Context.MODE_PRIVATE) }
    var notificationsEnabled by remember { mutableStateOf(NotificationManagerCompat.from(context).areNotificationsEnabled()) }
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        notificationsEnabled = NotificationManagerCompat.from(context).areNotificationsEnabled()
    }
    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        notificationsEnabled = NotificationManagerCompat.from(context).areNotificationsEnabled()
    }
    val prepareNotifications = {
        notificationsEnabled = NotificationManagerCompat.from(context).areNotificationsEnabled()
        if (!notificationsEnabled && !notificationPreferences.getBoolean("requested", false)) {
            notificationPreferences.edit().putBoolean("requested", true).apply()
            permissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }
    return notificationsEnabled to prepareNotifications
}

@Composable
internal fun NotificationNotice() {
    Text(nativeString(R.string.background_progress_notifications_are_disabled_enable_them), style = MaterialTheme.typography.bodySmall)
}
