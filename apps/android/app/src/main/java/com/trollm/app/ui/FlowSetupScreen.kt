package com.trollm.app.ui

import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.TextButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.trollm.app.BuildConfig
import com.trollm.app.R
import com.trollm.app.ModelCheckSelection
import com.trollm.app.ModelEngine
import com.trollm.app.ModelRequirement
import com.trollm.app.StatusTone
import com.trollm.app.modelByteSize
import com.trollm.app.modelDownloadFraction
import com.trollm.app.modelDownloadPercent
import com.trollm.app.modelDownloadTotal
import com.trollm.app.BundledStarter
import com.trollm.app.FlowSetup
import com.trollm.app.ModelTransferPhase
import com.trollm.app.SecretsStore
import com.trollm.app.SelectedAuthMode
import com.trollm.app.catchingOperation
import com.trollm.app.modelNextFileFreeSpace
import com.trollm.app.flowSetupOverrideStore
import com.trollm.app.modelDisplayLabel
import com.trollm.app.personalFlowId
import com.trollm.app.ReviewedModelChange
import com.trollm.app.reviewedModelChanges
import com.trollm.app.reviewedModelsAccepted
import com.trollm.app.ModelPreparationException
import com.trollm.app.ModelDownloadCoordinator
import com.trollm.app.ModelDownloadPolicy
import com.trollm.app.remainingModelDownloads
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import uniffi.trollm_uniffi.FlowInfo

/** Observe saved setup and model files. Mutations require an explicit user action. */
@Composable
internal fun FlowSetupScreen(
    pinned: FlowSetup,
    flow: FlowInfo,
    sourceInstallation: String?,
    starter: BundledStarter?,
    starting: Boolean,
    onStart: (configurationJson: String) -> Unit,
    onModelCheck: (ModelCheckSelection) -> Unit,
    onFrozenReplay: ((ModelCheckSelection) -> Unit)?,
    onBack: (() -> Unit)?,
    onOpenConnection: (String, String) -> Unit,
    inputs: @Composable ColumnScope.() -> Unit,
    operatorMode: Boolean = false,
    remoteAllowed: Boolean = true,
) {
    val flowSha = sourceInstallation ?: flow.sha256
    // The verified personal revision may already have owner-saved advanced
    // model overrides. Review those exact values before preparation or Start.
    val personalReviewRequired = sourceInstallation == null && personalFlowId(flow.id) && !operatorMode
    var acknowledgedModels by remember(flowSha, pinned.models, personalReviewRequired) {
        mutableStateOf<Map<String, ModelRequirement>?>(null)
    }
    fun modelReviewReady(descriptor: FlowSetup?): Boolean =
        reviewedModelsAccepted(personalReviewRequired, pinned, descriptor, acknowledgedModels)

    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val lifecycleState by lifecycle.currentStateFlow.collectAsState()
    val coordinator by remember(context.applicationContext) { lazy { ModelDownloadCoordinator.get(context) } }
    val scope = rememberCoroutineScope()
    val overrideStore = remember(context.applicationContext) { flowSetupOverrideStore(context) }
    var settingsError by remember(flowSha, pinned) { mutableStateOf<String?>(null) }
    var settingsRevision by remember(flowSha) { mutableStateOf(0) }
    var setup by remember(flowSha, pinned) { mutableStateOf<FlowSetup?>(null) }
    var states by remember(flowSha, pinned) { mutableStateOf<Map<String, ModelDownloadCoordinator.State>>(emptyMap()) }
    var inspectionError by remember(flowSha) { mutableStateOf<String?>(null) }
    var error by remember(flowSha) { mutableStateOf<String?>(null) }
    var checking by remember(flowSha) { mutableStateOf<String?>(null) }
    var preparing by remember(flowSha) { mutableStateOf(false) }
    var pendingSlots by remember(flowSha) { mutableStateOf<List<String>>(emptyList()) }
    var batchSlot by remember(flowSha) { mutableStateOf<String?>(null) }
    var allowMetered by rememberSaveable(flowSha) { mutableStateOf(false) }
    var advanced by rememberSaveable(flowSha) { mutableStateOf(false) }
    var technicalDetails by rememberSaveable(flowSha) { mutableStateOf(false) }
    var busy by remember(flowSha) { mutableStateOf(false) }
    var cancelTarget by remember(flowSha) { mutableStateOf<Pair<String, ModelRequirement>?>(null) }
    var checkTarget by remember(flowSha) { mutableStateOf<Pair<String, ModelCheckSelection>?>(null) }
    val refresh = remember(flowSha) { Channel<Unit>(Channel.CONFLATED) }
    val modelAccess = remember(flowSha) { Mutex() }
    val latestStart by rememberUpdatedState(onStart)
    var selectedSlot by rememberSaveable(flowSha) { mutableStateOf<String?>(null) }
    var selectedDigest by rememberSaveable(flowSha) { mutableStateOf<String?>(null) }

    // The caller holds modelAccess while reconciling transfers and publishing
    // the result. A routine check only changes the UI when it has new evidence.
    suspend fun inspectModels(descriptor: FlowSetup): Boolean {
        if (descriptor.models.isEmpty()) return true
        return try {
            states = coordinator.inspect(descriptor) { slot ->
                withContext(Dispatchers.Main) { checking = slot }
            }
            inspectionError = null
            true
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: ModelPreparationException) {
            inspectionError = failure.message ?: "Could not inspect model storage."
            false
        } catch (_: Exception) {
            inspectionError = "Could not inspect model storage."
            false
        } finally {
            checking = null
        }
    }

    fun modelAction(action: suspend () -> Unit) {
        if (busy || starting) return
        busy = true
        scope.launch {
            try {
                modelAccess.withLock { action() }
            } finally {
                busy = false
                refresh.trySend(Unit)
            }
        }
    }

    val importPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val slot = selectedSlot
        val expected = selectedDigest
        selectedSlot = null
        selectedDigest = null
        val model = slot?.let { setup?.models?.get(it) }
        if (uri != null && model != null && model.sha256 == expected && modelReviewReady(setup)) {
            modelAction {
                if (setup?.models?.get(slot) != model || !modelReviewReady(setup)) return@modelAction
                checking = slot
                try {
                    coordinator.importSelected(model, uri)
                    error = null
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    error = "Could not import the file. Check the flow’s model size and SHA-256 and available storage."
                } finally {
                    checking = null
                }
            }
        }
    }
    val selectLocalModel: (String, ModelRequirement) -> Unit = { slot, model ->
        if (setup?.models?.get(slot) == model && modelReviewReady(setup)) {
            selectedSlot = slot
            selectedDigest = model.sha256
            importPicker.launch(arrayOf("*/*"))
        }
    }
    val inputScroll = rememberScrollState()

    val closeAdvanced = { advanced = false }
    BackHandler(enabled = advanced && !starting, onBack = closeAdvanced)

    LaunchedEffect(flowSha, pinned) {
        catchingOperation {
            withContext(Dispatchers.IO) { overrideStore.load(flowSha, pinned) }
        }.onSuccess {
            setup = it
        }.onFailure {
            setup = pinned
            settingsError = "Saved advanced settings are invalid. Save corrected settings or restore defaults."
        }
    }

    val connections = setup?.connections.orEmpty()
    val signInConnections = remember(connections, remoteAllowed) {
        setup?.requiredSignInConnections(remoteAllowed).orEmpty()
    }
    var savedConnections by remember(connections) { mutableStateOf<Map<String, SavedSignIn>>(emptyMap()) }
    var signInCheck by remember(flowSha) { mutableStateOf(0) }
    LaunchedEffect(signInConnections, lifecycle, signInCheck) {
        if (signInConnections.isEmpty()) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            savedConnections = emptyMap()
            savedConnections = withContext(Dispatchers.IO) {
                signInConnections.mapValues { (name, connection) ->
                    catchingOperation {
                        val secrets = SecretsStore(context.applicationContext)
                        val saved = when (secrets.selectedAuthMode(name)) {
                            SelectedAuthMode.BEARER -> secrets.token(name, connection.url) != null
                            SelectedAuthMode.OAUTH -> secrets.oauthGrants.pin(name, connection.url) != null
                            else -> false
                        }
                        if (saved) SavedSignIn.SAVED else SavedSignIn.MISSING
                    }.getOrDefault(SavedSignIn.UNREADABLE)
                }
            }
        }
    }

    val connectionBlocker = signInConnections.entries.firstOrNull { savedConnections[it.key] != SavedSignIn.SAVED }
        ?.takeIf { starter == BundledStarter.BROWSER_SUMMARY }
    val connectionBlocked by rememberUpdatedState(connectionBlocker != null)

    DisposableEffect(context, flowSha) {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context?, intent: Intent?) {
                if (intent?.action == DownloadManager.ACTION_DOWNLOAD_COMPLETE) refresh.trySend(Unit)
            }
        }
        // DownloadManager may send from a privileged UID other than system UID.
        // The broadcast is a refresh hint only; all IDs/status come from our store.
        ContextCompat.registerReceiver(context, receiver, IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE), ContextCompat.RECEIVER_EXPORTED)
        onDispose { context.unregisterReceiver(receiver) }
    }

    val effective = setup
    val modelChanges = if (personalReviewRequired && effective != null) reviewedModelChanges(pinned, effective) else emptyList()
    val reviewedReady = modelReviewReady(effective)
    val engineBlocker = effective?.unavailableModelEngineReason(BuildConfig.BITNET_I2S)
    LaunchedEffect(setup, lifecycle, refresh, engineBlocker) {
        val descriptor = setup ?: return@LaunchedEffect
        if (descriptor.models.isEmpty() || engineBlocker != null) {
            pendingSlots = emptyList()
            batchSlot = null
            preparing = false
            states = emptyMap()
            inspectionError = null
            return@LaunchedEffect
        }
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            // UI-scoped observation only; Android owns transfers while stopped.
            while (isActive) {
                modelAccess.withLock {
                    if (!busy && setup == descriptor) inspectModels(descriptor)
                }
                // A completion broadcast wakes the observer without interrupting
                // verification already in progress.
                withTimeoutOrNull(1500) { refresh.receive() }
            }
        }
    }

    LaunchedEffect(preparing, pendingSlots, states, setup, busy, starting, lifecycleState, inspectionError, connectionBlocker, engineBlocker, reviewedReady) {
        val descriptor = setup ?: return@LaunchedEffect
        if (!preparing || !reviewedReady || starting || busy || settingsError != null || inspectionError != null ||
            !lifecycleState.isAtLeast(Lifecycle.State.STARTED) || states.keys != descriptor.models.keys) return@LaunchedEffect
        if (connectionBlocker != null || engineBlocker != null) {
            preparing = false
            return@LaunchedEffect
        }
        if (states.values.any { it.downloading }) return@LaunchedEffect
        // A failed transfer stops the explicit batch rather than silently retrying.
        if (batchSlot?.let { states[it]?.path == null } == true) {
            preparing = false
            return@LaunchedEffect
        }
        val next = pendingSlots.firstOrNull { states[it]?.path == null && descriptor.models[it]?.requiresLocalFile == false }
        if (next == null) {
            preparing = false
            return@LaunchedEffect
        }
        val policy = ModelDownloadPolicy(allowMetered)
        // Screen ownership survives effect restarts; leaving the screen may
        // cancel admission, while Android retains any already-enqueued request.
        modelAction {
            try {
                // The observer may have completed another read while this
                // action was waiting to acquire modelAccess.
                if (setup != descriptor || !modelReviewReady(descriptor) || connectionBlocked || inspectionError != null ||
                    !lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED) ||
                    states.values.any { it.downloading } || states[next]?.path != null ||
                    batchSlot?.let { states[it]?.path == null } == true) return@modelAction
                batchSlot = next
                pendingSlots = pendingSlots.dropWhile { it != next }.drop(1)
                val selectedModel = descriptor.models.getValue(next)
                    .copy(label = descriptor.modelDisplayLabel(next, pinned))
                coordinator.download(selectedModel, policy)
                inspectModels(descriptor)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: ModelPreparationException) {
                error = failure.message ?: "Could not start the model download."
                preparing = false
            } catch (_: Exception) {
                error = "Could not start the model download."
                preparing = false
            }
        }
    }

    val inspected = effective != null && states.keys == effective.models.keys && inspectionError == null
    val remaining = effective?.let { descriptor ->
        remainingModelDownloads(descriptor.models, states.filterValues { it.path != null }.keys)
    }.orEmpty()
    val allSlotsReady = inspected && states.values.all { it.path != null }
    val activeTransfer = states.entries.firstOrNull { it.value.downloading }
    val downloadsIdle = reviewedReady && engineBlocker == null && inspected && !starting && !busy && !preparing && checking == null && activeTransfer == null
    val stockBrowser = starter == BundledStarter.BROWSER_SUMMARY
    val hasOverrides = effective != null && (signInConnections.isNotEmpty() || effective.models.isNotEmpty() || settingsError != null)
    val openAdvanced = { advanced = true }
    val queueDownloads: (List<String>) -> Unit = { slots ->
        if (modelReviewReady(setup)) {
            pendingSlots = slots
            batchSlot = null
            preparing = true
            error = null
        }
    }

    fun updateSettings(descriptor: FlowSetup, updated: FlowSetup, failureMessage: String, write: suspend () -> Unit) {
        modelAction {
            if (setup != descriptor) return@modelAction
            // Reconcile a transfer that might have appeared since the settings
            // were displayed. Still allow recovery from an inspection failure.
            inspectModels(descriptor)
            if (states.values.any { it.downloading }) return@modelAction
            try {
                withContext(Dispatchers.IO) { write() }
                preparing = false
                states = emptyMap()
                setup = updated
                acknowledgedModels = null
                settingsRevision += 1
                settingsError = null
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                settingsError = failureMessage
            }
        }
    }

    val reviewPanel: @Composable () -> Unit = {
        if (effective != null && modelChanges.isNotEmpty()) {
            SavedModelSettingsReview(
                changes = modelChanges,
                acknowledged = reviewedReady,
                canAcknowledge = !starting && !busy && settingsError == null,
                canRestore = !starting && !busy && !preparing && checking == null &&
                    activeTransfer == null && (inspected || inspectionError != null),
                onAcknowledge = {
                    if (setup == effective) acknowledgedModels = effective.models
                },
                onRestore = {
                    updateSettings(effective, pinned, "Could not restore defaults.") { overrideStore.restore(flowSha) }
                },
            )
        }
    }

    checkTarget?.let { (slot, selection) ->
        ModelCheckConfirmation(
            selection,
            enabled = reviewedReady && !starting && !busy && checking == null && settingsError == null &&
                setup?.models?.get(slot) == selection.model && states[slot]?.path == selection.verifiedPath,
            onDismiss = { checkTarget = null },
            onStart = {
                checkTarget = null
                if (modelReviewReady(setup) && setup?.models?.get(slot) == selection.model) onModelCheck(selection)
            },
        )
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(if (advanced) rememberScrollState() else inputScroll).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(if (advanced) 16.dp else 24.dp),
    ) {
        if (operatorMode) {
            ScreenHeader(pinned.title, icon = flowGlyph(starter))
            inputs()
            val ready = allSlotsReady && settingsError == null && engineBlocker == null && !connectionBlocked
            when {
                starting -> StatusPanel("Starting run", tone = StatusTone.INFO)
                !ready && effective == null && settingsError == null ->
                    StatusPanel("Checking saved setup", tone = StatusTone.INFO)
                !ready -> StatusPanel("Owner setup required",
                    "Ask the owner to prepare the model or connection.",
                    StatusTone.WARNING)
            }
            if (ready) PrimaryAction(
                label = if (starting) "Starting…" else "Start run",
                icon = R.drawable.ic_play,
                enabled = !starting && downloadsIdle,
                onClick = {
                    val descriptor = checkNotNull(effective)
                    modelAction {
                        if (setup == descriptor && inspectModels(descriptor) && !connectionBlocked &&
                            states.keys == descriptor.models.keys && states.values.all { it.path != null } &&
                            lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) {
                            latestStart(descriptor.configuration(states.mapValues { requireNotNull(it.value.path) }))
                        }
                    }
                },
            )
        } else if (advanced && effective != null) {
            ScreenHeader("Setup details", onBack = closeAdvanced.takeUnless { starting }, subtitle = pinned.title, icon = R.drawable.ic_tune)
            reviewPanel()
            DisclosureRow("Flow identity", technicalDetails) { technicalDetails = !technicalDetails }
            if (technicalDetails) SelectionContainer {
                Text(
                    "Flow ID · ${flow.id}\nVersion · ${flow.version}\nFlow SHA-256 · ${flow.sha256}",
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            effective.models.forEach { (slot, model) ->
                val state = states[slot]
                ContentCard {
                    SectionHeading(effective.modelDisplayLabel(slot, pinned))
                    if (model.engine == ModelEngine.BITNET) Text(model.engine.displayName)
                    Text(modelByteSize(model.sizeBytes), style = MaterialTheme.typography.bodyMedium)
                    when {
                        engineBlocker != null -> Text(engineBlocker)
                        checking == slot -> Text("Verifying file")
                        state?.path != null -> {
                            Text("Verified and saved")
                            val enabled = reviewedReady && !starting && !busy && settingsError == null && inspectionError == null
                            val selection = ModelCheckSelection(effective.modelDisplayLabel(slot, pinned), model, state.path)
                            if (BuildConfig.DIAGNOSTIC) SecondaryAction(
                                label = "Check this model",
                                enabled = enabled,
                                onClick = { if (modelReviewReady(setup)) checkTarget = slot to selection },
                            )
                            if (onFrozenReplay != null) SecondaryAction(
                                label = "Run prompts from a file…",
                                enabled = enabled,
                                onClick = { if (modelReviewReady(setup)) onFrozenReplay(selection) },
                            )
                        }
                        state?.downloading == true -> {
                            ModelTransfer(state)
                            SecondaryAction(
                                "Cancel download", { cancelTarget = slot to model },
                                enabled = !busy && checking == null, destructive = true,
                            )
                        }
                        !inspected -> Text("Checking saved files")
                        else -> {
                            state?.message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                            if (model.requiresLocalFile) Text("Requires a local GGUF file")
                            else SecondaryAction(
                                label = if (state?.message != null) "Retry download" else "Download model",
                                onClick = { queueDownloads(listOf(slot)) },
                                enabled = downloadsIdle && settingsError == null && connectionBlocker == null,
                            )
                            if (BuildConfig.DIAGNOSTIC) {
                                SecondaryAction(
                                    label = "Use local GGUF",
                                    enabled = downloadsIdle && settingsError == null,
                                    onClick = { selectLocalModel(slot, model) },
                                )
                            }
                        }
                    }
                }
            }
            connections.filterValues { it.isAnonymous }.forEach { (name, connection) ->
                AnonymousConnection(name, connection.url)
            }
            signInConnections.forEach { (name, connection) ->
                if (savedConnections[name] == SavedSignIn.UNREADABLE) {
                    Text("$name · Could not read saved sign-in", style = MaterialTheme.typography.bodyMedium)
                } else {
                    SecondaryAction("Set up $name connection", { onOpenConnection(name, connection.url) }, enabled = !starting)
                }
            }
            if (hasOverrides) FlowSetupAdvancedSettings(
                defaults = pinned,
                effective = effective,
                resetKey = settingsRevision,
                enabled = !starting && !busy && checking == null && !preparing &&
                    activeTransfer == null && (inspected || inspectionError != null),
                onSave = { updated ->
                    updateSettings(effective, updated, "Could not save advanced settings.") {
                        overrideStore.save(flowSha, pinned, updated)
                    }
                },
                onRestore = {
                    updateSettings(effective, pinned, "Could not restore defaults.") { overrideStore.restore(flowSha) }
                },
            )
        } else {
            ScreenHeader(pinned.title, onBack = onBack, subtitle = pinned.description.takeIf { starter == null },
                icon = flowGlyph(starter))
            reviewPanel()
            inputs()
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                SectionHeading("Before you run", icon = R.drawable.ic_chip)
                if (stockBrowser) {
                    Text(
                        "Have your E2LLM browser connected and its name or ID ready. Browser availability is checked during the run.",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
                connections.forEach { (name, connection) ->
                    val serviceName = if (stockBrowser) "E2LLM" else name
                    val saved = savedConnections[name]
                    if (connection.isAnonymous) {
                        AnonymousConnection(serviceName, connection.url)
                    } else if (connectionBlocker?.key != name) {
                        Text(when (saved) {
                            SavedSignIn.SAVED -> "$serviceName · Sign-in saved"
                            SavedSignIn.MISSING -> "$serviceName · ${signInMethod(connection.auth)} setup available"
                            SavedSignIn.UNREADABLE -> "$serviceName · Could not read saved sign-in"
                            null -> "$serviceName · Checking saved sign-in"
                        }, style = MaterialTheme.typography.bodyMedium)
                        if (saved == SavedSignIn.MISSING) SecondaryAction(
                            "Set up $name connection", { onOpenConnection(name, connection.url) }, enabled = !starting,
                        )
                    }
                }
                when {
                    engineBlocker != null -> StatusPanel("Model engine unavailable", engineBlocker, StatusTone.WARNING)
                    settingsError != null -> {
                        StatusPanel("Check advanced settings", settingsError, StatusTone.ERROR)
                        PrimaryAction("Review setup details", openAdvanced, enabled = !starting)
                    }
                    checking != null -> StatusPanel(
                        "Verifying model file", "Checking the file before use.", StatusTone.INFO,
                        Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                    activeTransfer != null -> {
                        val (slot, state) = activeTransfer
                        val model = effective?.models?.get(slot)
                        ModelTransfer(state)
                        if (model != null) SecondaryAction(
                            "Cancel download", { cancelTarget = slot to model },
                            enabled = !busy && checking == null, destructive = true,
                        )
                    }
                    connectionBlocker != null -> {
                        val (name, connection) = connectionBlocker
                        val serviceName = if (stockBrowser) "E2LLM" else name
                        val liveStatus = Modifier.semantics { liveRegion = LiveRegionMode.Polite }
                        when (savedConnections[name]) {
                            null -> StatusPanel("Checking saved sign-in", tone = StatusTone.INFO, modifier = liveStatus)
                            SavedSignIn.UNREADABLE -> {
                                StatusPanel("Could not read saved sign-in for $serviceName",
                                    tone = StatusTone.ERROR, modifier = liveStatus)
                                PrimaryAction(
                                    label = "Check saved sign-in again",
                                    onClick = { signInCheck++ },
                                    enabled = !starting,
                                )
                            }
                            SavedSignIn.MISSING -> {
                                StatusPanel("Sign in to $serviceName", signInMethod(connection.auth),
                                    StatusTone.WARNING, liveStatus)
                                PrimaryAction(
                                    label = "Set up $serviceName connection",
                                    icon = R.drawable.ic_link,
                                    onClick = { onOpenConnection(name, connection.url) },
                                    enabled = !starting,
                                )
                            }
                            SavedSignIn.SAVED -> Unit
                        }
                    }
                    inspectionError != null -> StatusPanel(
                        "Model files could not be checked", inspectionError, StatusTone.ERROR,
                        Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                    !inspected || remaining.isEmpty() && !allSlotsReady -> StatusPanel("Checking saved files", tone = StatusTone.INFO,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    remaining.values.any { it.requiresLocalFile } -> {
                        val (slot, model) = remaining.entries.first { it.value.requiresLocalFile }
                        StatusPanel(
                            "Local GGUF required",
                            "${effective?.modelDisplayLabel(slot, pinned) ?: model.label} · ${modelByteSize(model.sizeBytes)}. Match the selected SHA-256.",
                            StatusTone.WARNING,
                            Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                        if (BuildConfig.DIAGNOSTIC) {
                            PrimaryAction("Use local GGUF", { selectLocalModel(slot, model) },
                                enabled = downloadsIdle && settingsError == null)
                        } else Text("Choose the pinned local file using the diagnostic app.")
                    }
                    remaining.isNotEmpty() -> {
                        val total = modelByteSize(modelDownloadTotal(remaining.values.map { it.sizeBytes }))
                        val freeSpace = modelByteSize(modelNextFileFreeSpace(remaining.values.first().sizeBytes))
                        val failedTransfer = remaining.keys.firstNotNullOfOrNull { states[it]?.message }
                        StatusPanel(
                            title = if (preparing || busy) "Queuing model download" else if (remaining.size == 1) "Model download needed" else "Model downloads needed",
                            message = "$total to download. The next file needs $freeSpace free, including 256 MiB headroom.",
                            tone = StatusTone.WARNING,
                            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                        failedTransfer?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                        MeteredDataSetting(allowMetered, downloadsIdle, onChange = { allowMetered = it })
                        if (remaining.size > 1) Text(
                            "Keep this screen open to queue the next model. A queued transfer can continue after you leave.",
                            style = MaterialTheme.typography.bodySmall,
                        )
                        PrimaryAction(
                            label = when {
                                remaining.size > 1 -> "Download remaining models · $total"
                                failedTransfer != null -> "Retry download · $total"
                                else -> "Download model · $total"
                            },
                            onClick = { queueDownloads(remaining.keys.toList()) },
                            icon = R.drawable.ic_download,
                            enabled = downloadsIdle,
                        )
                    }
                    effective != null -> {
                        StatusPanel(
                            if (effective.models.isEmpty()) "No model files required"
                            else if (modelChanges.isNotEmpty()) "Model files verified · saved settings"
                            else "Models verified and saved",
                            tone = StatusTone.SUCCESS,
                            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                        PrimaryAction(
                            label = if (starting) "Starting…" else "Start run",
                            icon = R.drawable.ic_play,
                            onClick = {
                                modelAction {
                                    if (setup == effective && modelReviewReady(effective) && inspectModels(effective) &&
                                        modelReviewReady(effective) && !connectionBlocked &&
                                        states.keys == effective.models.keys && states.values.all { it.path != null } &&
                                        lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) {
                                        latestStart(effective.configuration(states.mapValues { requireNotNull(it.value.path) }))
                                    }
                                }
                            },
                            enabled = downloadsIdle,
                        )
                    }
                }
                if (effective != null && settingsError == null) {
                    SecondaryAction("Setup details", openAdvanced, enabled = !starting, icon = R.drawable.ic_tune)
                }
            }
        }
        if (advanced && !operatorMode) settingsError?.let { StatusPanel("Check advanced settings", it, StatusTone.ERROR) }
        error?.let { StatusPanel("Model preparation", it, StatusTone.ERROR) }
    }

    cancelTarget?.let { (slot, model) ->
        val descriptor = setup
        val current = states[slot]
        val canCancel = !busy && checking == null && descriptor?.models?.get(slot) == model && current?.downloading == true && current.path == null
        AlertDialog(
            onDismissRequest = { cancelTarget = null },
            title = { Text("Cancel this download?") },
            text = { Text("Downloaded progress for this model will be discarded. Ready models stay saved. Any remaining models in this batch will stop queuing.") },
            dismissButton = { TextButton(onClick = { cancelTarget = null }) { Text("Keep downloading") } },
            confirmButton = {
                TextButton(colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error), enabled = canCancel, onClick = {
                    // Claim before suspension, then refresh Android state: a dialog can
                    // remain open while a transfer finishes or its model changes.
                    if (canCancel && descriptor != null) {
                        cancelTarget = null
                        modelAction {
                            try {
                                if (setup == descriptor) {
                                    preparing = false
                                    pendingSlots = emptyList()
                                    if (inspectModels(descriptor) && states[slot]?.let { it.downloading && it.path == null } == true) {
                                        coordinator.cancel(model)
                                        inspectModels(descriptor)
                                    }
                                }
                            } catch (cancelled: CancellationException) { throw cancelled }
                            catch (_: Exception) { error = "Could not cancel the download." }
                        }
                    }
                }) { Text("Cancel download") }
            },
        )
    }
}


private fun transferTitle(phase: ModelTransferPhase?): String = when (phase) {
    ModelTransferPhase.QUEUED -> "Download queued"
    ModelTransferPhase.WAITING_FOR_NETWORK -> "Waiting for network"
    ModelTransferPhase.PAUSED -> "Download paused"
    ModelTransferPhase.TRANSFERRING -> "Downloading model"
    null -> "Queuing model download"
}

@Composable
private fun ModelTransfer(state: ModelDownloadCoordinator.State) {
    StatusPanel(transferTitle(state.transferPhase), tone = StatusTone.INFO,
        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
    state.message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
    if (state.transferPhase != ModelTransferPhase.TRANSFERRING) return
    val fraction = modelDownloadFraction(state.downloaded, state.total)
    if (fraction == null) LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
    else {
        LinearProgressIndicator(progress = { fraction }, modifier = Modifier.fillMaxWidth())
        val percent = requireNotNull(modelDownloadPercent(state.downloaded, state.total))
        Text(
            "${modelByteSize(state.downloaded)} of ${modelByteSize(state.total)} · $percent%",
            style = MaterialTheme.typography.bodySmall,
        )
    }
}

@Composable
private fun MeteredDataSetting(allowed: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = MaterialTheme.shapes.medium,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)
                .toggleable(value = allowed, enabled = enabled, role = Role.Switch, onValueChange = onChange)
                .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("Allow metered data", style = MaterialTheme.typography.titleSmall)
                Text(
                    ModelDownloadPolicy(allowed).description,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            Switch(checked = allowed, onCheckedChange = null, enabled = enabled)
        }
    }
}


@Composable
private fun AnonymousConnection(name: String, url: String) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text("$name · No sign-in required", style = MaterialTheme.typography.bodyMedium)
        Text(url, style = MaterialTheme.typography.bodySmall)
    }
}

private fun signInMethod(auth: String): String =
    if (auth == "oauth") "OAuth sign-in" else "Manual Bearer token"

private enum class SavedSignIn { SAVED, MISSING, UNREADABLE }

@Composable
private fun SavedModelSettingsReview(
    changes: List<ReviewedModelChange>,
    acknowledged: Boolean,
    canAcknowledge: Boolean,
    canRestore: Boolean,
    onAcknowledge: () -> Unit,
    onRestore: () -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        StatusPanel(
            "Saved model settings differ from the reviewed revision",
            if (acknowledged) "Using the saved settings for this setup."
            else "Review the effective model and settings before downloading or starting this revision.",
            StatusTone.WARNING,
        )
        changes.forEach { model ->
            Text("Model slot · ${model.slot}", style = MaterialTheme.typography.labelMedium)
            Text("Reviewed model · ${model.reviewedLabel}")
            Text("Effective model · ${model.effectiveLabel}", style = MaterialTheme.typography.titleSmall)
            SelectionContainer {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (model.reviewedSha256 != model.effectiveSha256) {
                        Text("Reviewed SHA-256")
                        Text(model.reviewedSha256, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                    }
                    Text("Effective SHA-256")
                    Text(model.effectiveSha256, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                }
            }
            Text("Effective source · ${model.source}", style = MaterialTheme.typography.bodyMedium)
            if (model.changes.isNotEmpty()) Text("Reviewed → Saved", style = MaterialTheme.typography.labelMedium)
            model.changes.forEach { change ->
                Text("${change.label} · ${change.reviewed} → ${change.effective}",
                    style = MaterialTheme.typography.bodyMedium)
            }
        }
        if (!acknowledged) PrimaryAction("Use saved model settings", onAcknowledge, enabled = canAcknowledge)
        SecondaryAction("Restore defaults", onRestore, enabled = canRestore)
    }
}
