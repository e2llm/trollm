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
import com.trollm.app.presentRun
import com.trollm.app.runFailureRecovery
import com.trollm.app.runCommandControls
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
    LaunchedEffect(runtime, flow.sha256, sourceInstallation, setupChecked, setup) {
        if (setupChecked && setup == null) {
            hasDeclaredModelSlots = catchingOperation {
                withContext(Dispatchers.IO) { runtime.flowHasDeclaredModelSlots(flow.sha256, sourceInstallation) }
            }.getOrNull()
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
                    (personalFlow || personalInstallation != null || parsed?.sharing != null || tools || operatorInstallation != null)) {
                    runtime.flowInstallationSha256(flow.sha256).also { exact ->
                        val expected = listOfNotNull(operatorInstallation, sharedDraft?.installation, personalInstallation)
                        check(expected.all { it == exact }) {
                            "The prepared input belongs to a different flow version."
                        }
                    }
                } else null
                Triple(parsed, tools, identity)
            }
        }.onSuccess { (descriptor, tools, identity) ->
            setup = descriptor
            hasRecordableTools = tools
            flowInstallation = identity
            setupChecked = true
        }.onFailure { error = operationError(UiOperation.LOAD_SETUP, it) }
    }

    val descriptor = setup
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
            error = UiError("The personal revision could not be verified. Reopen its installed revision before starting.", null)
            return@startRun
        }
        if (sharedDraft?.filesId != null && shareItems == null) {
            error = UiError("The shared files are unavailable. Share them again to start.", null)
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
        if (runStartViewModel.start(runScreenKey, context.applicationContext, runtime, request)) {
            prepareNotifications()
        }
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
            if (runStartViewModel.start(runScreenKey, context.applicationContext, runtime, request)) {
                prepareNotifications()
            }
        }
    }
    val form: @Composable ColumnScope.() -> Unit = {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (fields.isEmpty()) {
                OutlinedTextField(
                    value = userInput,
                    onValueChange = { userInput = it; inputEdited = true },
                    enabled = !starting,
                    label = { Text(descriptor?.inputLabel ?: "Input") },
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
                                Text("${item.mimeType} · ${item.size} bytes")
                                SelectionContainer { Text("SHA-256 ${item.sha256}", style = MaterialTheme.typography.bodySmall) }
                            }
                        } else {
                            Text(fieldError ?: when {
                                shareFilesFailed -> "Shared files are unavailable. Share them again to continue."
                                sharedDraft?.filesId != null -> "Checking shared files…"
                                else -> "Share files from another app to fill this field."
                            })
                        }
                        return@forEach
                    }
                    val isUrl = field.kind == "url"
                    OutlinedTextField(
                        value = structuredValues[field.key].orEmpty(),
                        onValueChange = {
                            structuredValues = structuredValues + (field.key to it)
                            inputEdited = true
                        },
                        enabled = !starting,
                        label = { Text(field.label) },
                        placeholder = { field.placeholder?.let { Text(it) } },
                        isError = fieldError != null,
                        supportingText = {
                            val need = if (field.required) "Required" else "Optional"
                            Text(fieldError ?: if (isUrl) "$need · HTTP or HTTPS URL" else need)
                        },
                        singleLine = isUrl,
                        keyboardOptions = KeyboardOptions(keyboardType = if (isUrl) KeyboardType.Uri else KeyboardType.Text),
                        modifier = Modifier.fillMaxWidth().focusRequester(focusers.getValue(field.key)),
                    )
                }
            }
            if (!inputEdited && (starter == BundledStarter.TEXT_SUMMARY || starter == BundledStarter.CHECK_TOTAL)) {
                SecondaryAction("Use editable example", enabled = !starting, onClick = {
                    if (starter == BundledStarter.TEXT_SUMMARY) {
                        userInput = "The library will open an hour later on Friday for staff training. Books can still be returned through the outside slot."
                    } else {
                        structuredValues = mapOf("text" to "Two items cost 39.99 and 40.10.", "budget" to "80")
                    }
                    inputEdited = true
                })
            }
            if (operatorMode && operatorRemoteAllowed == false) StatusPanel(
                "Remote tools off",
                "Local steps can run. If a step needs a remote tool, the run will stop.",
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
                        Text("Save tool calls and results")
                        Text("Keep the original tool arguments and results on this device for later replay.",
                            style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
            if (!notificationsEnabled && starting) NotificationNotice()
            (error ?: (startPhase as? RunStartPhase.NotDispatched)?.error)?.let {
                if (operatorMode) Text(it.summary) else OperationError(it)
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
                    "Start could not be confirmed",
                    if (operatorMode) "Ask the owner to recover the previous start."
                    else "A run may already have started. Check run history for a record of the request.",
                    StatusTone.WARNING,
                    Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
            } else {
                StatusPanel(
                    "A previous start request is still being recorded",
                    tone = StatusTone.INFO,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
            }
            if (!operatorMode) {
                PrimaryAction("Review run history", onClick = onBack)
                unconfirmed?.diagnostic?.let { TechnicalDetails(it) }
            }
        }
    } else if (descriptor != null && stockChecked) {
        FlowSetupScreen(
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
                starting -> StatusPanel("Starting run", tone = StatusTone.INFO)
                setupChecked && stockChecked -> {
                    if (hasDeclaredModelSlots == false) {
                        StatusPanel("No model files required", tone = StatusTone.SUCCESS)
                    }
                    PrimaryAction("Start run", onClick = { startRun(null) }, icon = R.drawable.ic_play)
                }
                error == null -> StatusPanel("Checking flow setup", tone = StatusTone.INFO)
                !setupChecked -> error?.let { OperationError(it) }
            }
            if (!operatorMode) TechnicalDetails("Flow ID: ${flow.id}\nBundle SHA-256: ${flow.sha256}")
        }
    }
}

private data class RunIdentity(
    val summary: RunSummaryInfo?,
    val title: String?,
    val source: Boolean?,
    val diagnosticCeiling: DiagnosticLevel?,
    val modelCheck: Boolean,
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
    var observation by remember(runId) { mutableStateOf<RunStatusInfo?>(null) }
    var pollingError by remember(runId) { mutableStateOf<UiError?>(null) }
    var error by remember(runId) { mutableStateOf<UiError?>(null) }
    var lines by remember(runId) { mutableStateOf<List<String>>(emptyList()) }
    var cursor by remember(runId) { mutableStateOf(0uL) }
    var olderEventsOmitted by remember(runId) { mutableStateOf(false) }
    var lastStep by remember(runId) { mutableStateOf<String?>(null) }
    var showTroubleshooting by rememberSaveable(runId) { mutableStateOf(false) }
    var showSourceReport by rememberSaveable(runId) { mutableStateOf(false) }
    var artifactPreview by remember(runId) { mutableStateOf<String?>(null) }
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
                if (modelCheck) "On-device model check" else setup.getOrNull()?.title,
                isSource,
                if (modelCheck) DiagnosticLevel.RECEIPTS else setup.map { diagnosticCaptureCeiling(it?.diagnosticCapture) }.getOrNull(),
                modelCheck,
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
                        "#${event.seq} ${renderEvent(event)}"
                    }
                    val retained = TechnicalEvents.append(lines, incoming)
                    olderEventsOmitted = olderEventsOmitted || result.olderEventsOmitted ||
                        retained.size < lines.size + incoming.size
                    lines = retained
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
    LaunchedEffect(runtime, runId, lifecycle) {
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
                            error = UiError("The worker changed. Check progress and choose Cancel again.")
                        else -> error = UiError("Could not confirm cancellation request. Check the worker and try again.")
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
            title = { Text("Cancel this run?") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("The run will stop at its next safe boundary. Remote actions may already have happened. Cancelling does not undo them.")
                    if (cancelGeneration != null && cancelGeneration != fallbackGeneration) {
                        Text("Worker ownership changed or progress is available again. Close this confirmation and check its status.")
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
                ) { Text("Cancel run") }
            },
            dismissButton = { TextButton(onClick = { confirmCancel = false }) { Text("Keep run") } },
        )
    }

    val summary = identity?.summary
    val flowSha = summary?.flowSha256 ?: flow?.sha256
    val flowId = summary?.flowId ?: flow?.id
    val title = identity?.title ?: flowId ?: "Saved run"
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
        "Started ${DateFormat.getDateFormat(context).format(date)} at ${DateFormat.getTimeFormat(context).format(date)}"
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
            "Remote tools off", style = MaterialTheme.typography.bodyMedium,
        )

        if (runId in unconfirmedWorkers) StatusPanel(
            "Worker stop unconfirmed",
            "The app will check worker ownership before starting another run.",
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
                    "Progress unavailable", "The worker may still be active.", StatusTone.WARNING,
                    Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    prominent = true,
                )
                presentation == null -> StatusPanel(
                    "Checking saved progress", tone = StatusTone.INFO,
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
                        is RunPhaseApi.Succeeded -> "The flow's completion checks passed."
                        else -> when (presentation.label) {
                            "Interrupted" -> "Restore progress using the saved run."
                            "Paused" -> (status?.phase as? RunPhaseApi.Paused)?.reason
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
                SectionHeading("Last recorded step", icon = R.drawable.ic_flow_graph)
                Text(
                    lastStep ?: if (olderEventsOmitted) "No step in the available events." else "No step recorded yet.",
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
            if (presentation?.isTerminal == true) {
                val report = status?.finalReport
                if (identity?.modelCheck == false && report != null) {
                    Surface(shape = MaterialTheme.shapes.large, color = MaterialTheme.colorScheme.surface) {
                        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            SectionHeading("Answer", icon = R.drawable.ic_flow_text)
                            if (verifiedStarter != null) Text("Written by a model", style = MaterialTheme.typography.bodySmall)
                            if (operatorMode) Text(report, style = MaterialTheme.typography.bodyLarge)
                            else SelectionContainer { Text(report, style = MaterialTheme.typography.bodyLarge) }
                        }
                    }
                    if (!operatorMode) PrimaryAction(
                        "Copy answer",
                        icon = R.drawable.ic_copy,
                        onClick = { scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText("Answer", report))) } },
                    )
                    if ((!operatorMode || operatorShare) && status?.phase is RunPhaseApi.Succeeded &&
                        identity?.sharing?.send?.any { it.artifact == null } == true) {
                        SecondaryAction("Share result", icon = R.drawable.ic_share, onClick = {
                            val share = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, report)
                            catchingOperation {
                                require(report.length <= 200_000)
                                context.startActivity(Intent.createChooser(share, "Share result"))
                            }.onFailure { error = UiError("Could not open Android sharing.", null) }
                        })
                    }
                } else if (identity?.modelCheck != true && identity != null) {
                    Text("This run has no answer.", style = MaterialTheme.typography.bodyMedium)
                }
                if (status?.phase is RunPhaseApi.Succeeded && status.workerActive == false) {
                    identity?.sharing?.send.orEmpty().filter { it.artifact != null }.forEach { result ->
                        SecondaryAction("View ${result.artifact}", enabled = !checkingArtifact, onClick = {
                            checkingArtifact = true
                            scope.launch {
                                catchingOperation {
                                    val bytes = withContext(Dispatchers.IO) {
                                        runtime.readShareArtifact(runId, checkNotNull(result.artifact), result.mimeType)
                                    }
                                    val heading = "${result.artifact} · ${result.mimeType} · ${bytes.size} bytes"
                                    artifactPreview = if (result.mimeType == "application/json" && bytes.size <= 16 * 1024) {
                                        heading + "\n" + bytes.toString(Charsets.UTF_8)
                                    } else heading
                                }.onFailure { error = UiError("The declared file is unavailable.", null) }
                                checkingArtifact = false
                            }
                        })
                        if (!operatorMode || operatorShare) SecondaryAction("Share ${result.artifact}", icon = R.drawable.ic_share, onClick = {
                            scope.launch {
                                catchingOperation {
                                    withContext(Dispatchers.IO) {
                                        runtime.readShareArtifact(runId, checkNotNull(result.artifact), result.mimeType)
                                    }
                                    openFlowResultChooser(context, runId, result)
                                }.onFailure { error = UiError("The declared file is unavailable for sharing.", null) }
                            }
                        })
                    }
                    artifactPreview?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                }
                if (!operatorMode && onEditRevision != null && status?.workerActive == false && controlsReady) {
                    val root = summary?.flowSha256
                    val pin = identity?.personalInstallation
                    if (root != null && pin != null) SecondaryAction("Edit this revision", onClick = { onEditRevision(root, pin) })
                }
                if (onStartAnother != null && status?.workerActive == false && controlsReady) {
                    PrimaryAction("Start another", onClick = onStartAnother, icon = R.drawable.ic_play)
                }
                status?.remoteToolDenial?.let { Text(it.message, style = MaterialTheme.typography.bodyMedium) }
                if (presentation.tone == StatusTone.ERROR && showRemoteMutationWarning(status?.remoteToolDenial)) {
                    runFailureRecovery(verifiedStarter)?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                }
            } else if (presentation != null) {
                if (presentation.canResume) {
                    PrimaryAction("Resume saved run", onClick = { requestCommand(RunCommand.RESUME) },
                        icon = R.drawable.ic_play,
                        enabled = controlsReady && resumeSetupReady(BuildConfig.DIAGNOSTIC, status?.workerActive == true, identity != null))
                }
                if (presentation.canPause) {
                    SecondaryAction("Pause run", onClick = { requestCommand(RunCommand.PAUSE) }, enabled = controlsReady, icon = R.drawable.ic_pause)
                }
                if (presentation.canCancel) {
                    SecondaryAction("Cancel run", onClick = {
                        cancelGeneration = null
                        confirmCancel = true
                    }, enabled = controlsReady, destructive = true, icon = R.drawable.ic_stop)
                }
                if (!operatorMode) Text("You can leave this screen and reopen this run from history.",
                    style = MaterialTheme.typography.bodyMedium)
            } else if (fallbackGeneration != null && (pollingError != null || progressStalled)) {
                Text("Progress evidence is unavailable. A remote action may already have taken effect.")
                SecondaryAction("Cancel run", onClick = {
                    cancelGeneration = fallbackGeneration
                    confirmCancel = true
                }, enabled = true, destructive = true, icon = R.drawable.ic_stop)
            }
            if (independentCancel != null || independentCancelSubmitting) {
                Text("Cancel requested. Waiting for the worker to stop.")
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
                DisclosureRow("Troubleshooting", showTroubleshooting) { showTroubleshooting = !showTroubleshooting }
                if (showTroubleshooting) {
                    val identifiers = listOfNotNull(
                        "Run ID · $runId",
                        flowId?.let { "Flow ID · $it" },
                        flowSha?.let { "Flow SHA-256 · $it" },
                        lastStep?.let { "Last recorded step · $it" },
                        presentation?.activityDetail?.let { "Model slot · $it" },
                    ).joinToString("\n")
                    SelectionContainer { Text(identifiers, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall) }
                    presentation?.details?.let { details ->
                        SelectionContainer { Text(details, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall) }
                    }
                    pollingError?.let { OperationError(it) }
                    SectionHeading("Activity log", icon = R.drawable.ic_history)
                    if (olderEventsOmitted) Text("This view omits older activity.")
                    if (lines.isEmpty()) {
                        Text("No activity recorded.", style = MaterialTheme.typography.bodyMedium)
                    } else {
                        SecondaryAction("Jump to latest", onClick = {
                            val latest = lines.lastIndex
                            if (latest >= 0) scope.launch { listState.scrollToItem(latest) }
                        })
                        SecondaryAction("Copy activity log", onClick = {
                            val events = lines.joinToString("\n")
                            scope.launch { clipboard.setClipEntry(ClipEntry(ClipData.newPlainText("Activity log", events))) }
                        })
                        LazyColumn(
                            state = listState,
                            modifier = Modifier.fillMaxWidth().heightIn(max = 240.dp),
                        ) {
                            items(lines, key = { it }) { line ->
                                SelectionContainer { Text(line, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall) }
                            }
                        }
                    }
                }
                if (identity?.source == true) {
                    DisclosureRow("Moray native report", showSourceReport) { showSourceReport = !showSourceReport }
                    if (showSourceReport) SourceRunReportPanel(runtime, runId, presentation?.canRetainSourceReport == true)
                }
            }

        }
        if (!notificationsEnabled && status?.workerActive == true) NotificationNotice()
        error?.let { if (operatorMode) Text(it.summary) else OperationError(it) }
        startedRunError?.let { if (operatorMode) Text(it.summary) else OperationError(it) }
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
    Text("Background progress notifications are disabled. Enable them in Android app settings.", style = MaterialTheme.typography.bodySmall)
}
