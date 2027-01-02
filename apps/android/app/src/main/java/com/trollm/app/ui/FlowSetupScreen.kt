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
import androidx.compose.runtime.key
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextDirection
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
import com.trollm.app.NativeMessage
import com.trollm.app.modelDownloadErrorText
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString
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
import uniffi.trollm_uniffi.TrollmRuntime

/** Observe saved setup and model files. Mutations require an explicit user action. */
@Composable
internal fun FlowSetupScreen(
    runtime: TrollmRuntime,
    installation: String?,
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
    var settingsError by remember(flowSha, pinned) { mutableStateOf<NativeMessage?>(null) }
    var settingsRevision by remember(flowSha) { mutableStateOf(0) }
    var setup by remember(flowSha, pinned) { mutableStateOf<FlowSetup?>(null) }
    var states by remember(flowSha, pinned) { mutableStateOf<Map<String, ModelDownloadCoordinator.State>>(emptyMap()) }
    var inspectionError by remember(flowSha) { mutableStateOf<NativeMessage?>(null) }
    var error by remember(flowSha) { mutableStateOf<NativeMessage?>(null) }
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
            inspectionError = failure.message?.let { NativeMessage(null, english = it) } ?: nativeMessage(R.string.could_not_inspect_model_storage)
            false
        } catch (_: Exception) {
            inspectionError = nativeMessage(R.string.could_not_inspect_model_storage)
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
                    error = nativeMessage(R.string.could_not_import_the_file_check_the)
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
            settingsError = nativeMessage(R.string.saved_advanced_settings_are_invalid_save_corrected)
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
                error = failure.message?.let { NativeMessage(null, english = it) } ?: nativeMessage(R.string.could_not_start_the_model_download)
                preparing = false
            } catch (_: Exception) {
                error = nativeMessage(R.string.could_not_start_the_model_download)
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

    fun updateSettings(descriptor: FlowSetup, updated: FlowSetup, failureMessage: NativeMessage, write: suspend () -> Unit) {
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
                    updateSettings(effective, pinned, nativeMessage(R.string.could_not_restore_defaults)) { overrideStore.restore(flowSha) }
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
                starting -> StatusPanel(nativeString(R.string.starting_run), tone = StatusTone.INFO)
                !ready && effective == null && settingsError == null ->
                    StatusPanel(nativeString(R.string.checking_saved_setup), tone = StatusTone.INFO)
                !ready -> StatusPanel(nativeString(R.string.owner_setup_required),
                    nativeString(R.string.ask_the_owner_to_prepare_the_model),
                    StatusTone.WARNING)
            }
            if (ready) PrimaryAction(
                label = if (starting) nativeString(R.string.starting) else nativeString(R.string.start_run),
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
            ScreenHeader(nativeString(R.string.setup_details), onBack = closeAdvanced.takeUnless { starting }, subtitle = pinned.title, icon = R.drawable.ic_tune)
            reviewPanel()
            DisclosureRow(nativeString(R.string.flow_identity), technicalDetails) { technicalDetails = !technicalDetails }
            if (technicalDetails) SelectionContainer {
                Text(
                    nativeString(R.string.flow_id_value_version_value_flow_sha, flow.id, flow.version, flow.sha256),
                    fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            effective.models.forEach { (slot, model) ->
                val state = states[slot]
                ContentCard {
                    SectionHeading(effective.modelDisplayLabel(slot, pinned, localize = true))
                    if (model.engine == ModelEngine.BITNET) Text(model.engine.displayName)
                    Text(modelByteSize(model.sizeBytes), style = MaterialTheme.typography.bodyMedium)
                    when {
                        engineBlocker != null -> Text(modelDownloadErrorText(engineBlocker))
                        checking == slot -> Text(nativeString(R.string.verifying_file))
                        state?.path != null -> {
                            Text(nativeString(R.string.verified_and_saved))
                            val enabled = reviewedReady && !starting && !busy && settingsError == null && inspectionError == null
                            val selection = ModelCheckSelection(effective.modelDisplayLabel(slot, pinned), model, state.path,
                                customSlot = slot.takeIf { model.sha256 != pinned.models.getValue(slot).sha256 })
                            if (BuildConfig.DIAGNOSTIC) SecondaryAction(
                                label = nativeString(R.string.check_this_model),
                                enabled = enabled,
                                onClick = { if (modelReviewReady(setup)) checkTarget = slot to selection },
                            )
                            if (onFrozenReplay != null) SecondaryAction(
                                label = nativeString(R.string.run_prompts_from_a_file),
                                enabled = enabled,
                                onClick = { if (modelReviewReady(setup)) onFrozenReplay(selection) },
                            )
                        }
                        state?.downloading == true -> {
                            ModelTransfer(state)
                            SecondaryAction(
                                nativeString(R.string.cancel_download), { cancelTarget = slot to model },
                                enabled = !busy && checking == null, destructive = true,
                            )
                        }
                        !inspected -> Text(nativeString(R.string.checking_saved_files))
                        else -> {
                            state?.message?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                            if (model.requiresLocalFile) Text(nativeString(R.string.requires_a_local_gguf_file))
                            else SecondaryAction(
                                label = if (state?.message != null) nativeString(R.string.retry_download) else nativeString(R.string.download_model),
                                onClick = { queueDownloads(listOf(slot)) },
                                enabled = downloadsIdle && settingsError == null && connectionBlocker == null,
                            )
                            if (BuildConfig.DIAGNOSTIC) {
                                SecondaryAction(
                                    label = nativeString(R.string.use_local_gguf),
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
                    Text(nativeString(R.string.value_could_not_read_saved_sign_in, name), style = MaterialTheme.typography.bodyMedium)
                } else {
                    SecondaryAction(nativeString(R.string.set_up_value_connection, name), { onOpenConnection(name, connection.url) }, enabled = !starting)
                }
            }
            if (hasOverrides) FlowSetupAdvancedSettings(
                defaults = pinned,
                effective = effective,
                resetKey = settingsRevision,
                enabled = !starting && !busy && checking == null && !preparing &&
                    activeTransfer == null && (inspected || inspectionError != null),
                onSave = { updated ->
                    updateSettings(effective, updated, nativeMessage(R.string.could_not_save_advanced_settings)) {
                        overrideStore.save(flowSha, pinned, updated)
                    }
                },
                onRestore = {
                    updateSettings(effective, pinned, nativeMessage(R.string.could_not_restore_defaults)) { overrideStore.restore(flowSha) }
                },
            )
        } else {
            ScreenHeader(pinned.title, onBack = onBack, subtitle = pinned.description.takeIf { starter == null },
                icon = flowGlyph(starter))
            reviewPanel()
            inputs()
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                SectionHeading(nativeString(R.string.before_you_run), icon = R.drawable.ic_chip)
                if (stockBrowser) {
                    Text(
                        nativeString(R.string.have_your_e2llm_browser_connected_and_its),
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
                            SavedSignIn.SAVED -> nativeString(R.string.value_sign_in_saved, serviceName)
                            SavedSignIn.MISSING -> nativeString(R.string.value_value_setup_available, serviceName, signInMethod(connection.auth))
                            SavedSignIn.UNREADABLE -> nativeString(R.string.value_could_not_read_saved_sign_in, serviceName)
                            null -> nativeString(R.string.value_checking_saved_sign_in, serviceName)
                        }, style = MaterialTheme.typography.bodyMedium)
                        if (saved == SavedSignIn.MISSING) SecondaryAction(
                            nativeString(R.string.set_up_value_connection, name), { onOpenConnection(name, connection.url) }, enabled = !starting,
                        )
                    }
                    // Check only the selected saved connection. Leaving this
                    // setup (including sign-in) discards the previous result.
                    if (remoteAllowed && installation != null && sourceInstallation == null &&
                        lifecycleState == Lifecycle.State.RESUMED && settingsError == null &&
                        (connection.isAnonymous || saved == SavedSignIn.SAVED)) {
                        key(installation, name, connection.url, settingsRevision) {
                            ConnectedTools(
                                endpoint = connection.url,
                                enabled = !starting,
                                check = {
                                    runtime.checkConnectedTools(
                                        flow.sha256, installation, name, connection.url, remoteAllowed,
                                    )
                                },
                            )
                        }
                    }
                }
                when {
                    engineBlocker != null -> StatusPanel(nativeString(R.string.model_engine_unavailable), modelDownloadErrorText(engineBlocker), StatusTone.WARNING)
                    settingsError != null -> {
                        StatusPanel(nativeString(R.string.check_advanced_settings), settingsError?.text(), StatusTone.ERROR)
                        PrimaryAction(nativeString(R.string.review_setup_details), openAdvanced, enabled = !starting)
                    }
                    checking != null -> StatusPanel(
                        nativeString(R.string.verifying_model_file), nativeString(R.string.checking_the_file_before_use), StatusTone.INFO,
                        Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                    activeTransfer != null -> {
                        val (slot, state) = activeTransfer
                        val model = effective?.models?.get(slot)
                        ModelTransfer(state)
                        if (model != null) SecondaryAction(
                            nativeString(R.string.cancel_download), { cancelTarget = slot to model },
                            enabled = !busy && checking == null, destructive = true,
                        )
                    }
                    connectionBlocker != null -> {
                        val (name, connection) = connectionBlocker
                        val serviceName = if (stockBrowser) "E2LLM" else name
                        val liveStatus = Modifier.semantics { liveRegion = LiveRegionMode.Polite }
                        when (savedConnections[name]) {
                            null -> StatusPanel(nativeString(R.string.checking_saved_sign_in), tone = StatusTone.INFO, modifier = liveStatus)
                            SavedSignIn.UNREADABLE -> {
                                StatusPanel(nativeString(R.string.could_not_read_saved_sign_in_for, serviceName),
                                    tone = StatusTone.ERROR, modifier = liveStatus)
                                PrimaryAction(
                                    label = nativeString(R.string.check_saved_sign_in_again),
                                    onClick = { signInCheck++ },
                                    enabled = !starting,
                                )
                            }
                            SavedSignIn.MISSING -> {
                                StatusPanel(nativeString(R.string.sign_in_to_value, serviceName), signInMethod(connection.auth),
                                    StatusTone.WARNING, liveStatus)
                                PrimaryAction(
                                    label = nativeString(R.string.set_up_value_connection, serviceName),
                                    icon = R.drawable.ic_link,
                                    onClick = { onOpenConnection(name, connection.url) },
                                    enabled = !starting,
                                )
                            }
                            SavedSignIn.SAVED -> Unit
                        }
                    }
                    inspectionError != null -> StatusPanel(
                        nativeString(R.string.model_files_could_not_be_checked), inspectionError?.text()?.let(::modelDownloadErrorText), StatusTone.ERROR,
                        Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                    !inspected || remaining.isEmpty() && !allSlotsReady -> StatusPanel(nativeString(R.string.checking_saved_files), tone = StatusTone.INFO,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                    remaining.values.any { it.requiresLocalFile } -> {
                        val (slot, model) = remaining.entries.first { it.value.requiresLocalFile }
                        StatusPanel(
                            nativeString(R.string.local_gguf_required),
                            nativeString(R.string.value_value_match_the_selected_sha_256, effective?.modelDisplayLabel(slot, pinned, localize = true) ?: model.label, modelByteSize(model.sizeBytes)),
                            StatusTone.WARNING,
                            Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                        if (BuildConfig.DIAGNOSTIC) {
                            PrimaryAction(nativeString(R.string.use_local_gguf), { selectLocalModel(slot, model) },
                                enabled = downloadsIdle && settingsError == null)
                        } else Text(nativeString(R.string.choose_the_pinned_local_file_using_the))
                    }
                    remaining.isNotEmpty() -> {
                        val total = modelByteSize(modelDownloadTotal(remaining.values.map { it.sizeBytes }))
                        val freeSpace = modelByteSize(modelNextFileFreeSpace(remaining.values.first().sizeBytes))
                        val failedTransfer = remaining.keys.firstNotNullOfOrNull { states[it]?.message }
                        StatusPanel(
                            title = if (preparing || busy) nativeString(R.string.queuing_model_download) else if (remaining.size == 1) nativeString(R.string.model_download_needed) else nativeString(R.string.model_downloads_needed),
                            message = nativeString(R.string.value_to_download_the_next_file_needs, total, freeSpace),
                            tone = StatusTone.WARNING,
                            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                        failedTransfer?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                        MeteredDataSetting(allowMetered, downloadsIdle, onChange = { allowMetered = it })
                        if (remaining.size > 1) Text(
                            nativeString(R.string.keep_this_screen_open_to_queue_the),
                            style = MaterialTheme.typography.bodySmall,
                        )
                        PrimaryAction(
                            label = when {
                                remaining.size > 1 -> nativeString(R.string.download_remaining_models_value, total)
                                failedTransfer != null -> nativeString(R.string.retry_download_value, total)
                                else -> nativeString(R.string.download_model_value, total)
                            },
                            onClick = { queueDownloads(remaining.keys.toList()) },
                            icon = R.drawable.ic_download,
                            enabled = downloadsIdle,
                        )
                    }
                    effective != null -> {
                        StatusPanel(
                            if (effective.models.isEmpty()) nativeString(R.string.no_model_files_required)
                            else if (modelChanges.isNotEmpty()) nativeString(R.string.model_files_verified_saved_settings)
                            else nativeString(R.string.models_verified_and_saved),
                            tone = StatusTone.SUCCESS,
                            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        )
                        PrimaryAction(
                            label = if (starting) nativeString(R.string.starting) else nativeString(R.string.start_run),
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
                    SecondaryAction(nativeString(R.string.setup_details), openAdvanced, enabled = !starting, icon = R.drawable.ic_tune)
                }
            }
        }
        if (advanced && !operatorMode) settingsError?.let { StatusPanel(nativeString(R.string.check_advanced_settings), it.text(), StatusTone.ERROR) }
        error?.let { StatusPanel(nativeString(R.string.model_preparation), modelDownloadErrorText(it.text()), StatusTone.ERROR) }
    }

    cancelTarget?.let { (slot, model) ->
        val descriptor = setup
        val current = states[slot]
        val canCancel = !busy && checking == null && descriptor?.models?.get(slot) == model && current?.downloading == true && current.path == null
        AlertDialog(
            onDismissRequest = { cancelTarget = null },
            title = { Text(nativeString(R.string.cancel_this_download)) },
            text = { Text(nativeString(R.string.downloaded_progress_for_this_model_will_be)) },
            dismissButton = { TextButton(onClick = { cancelTarget = null }) { Text(nativeString(R.string.keep_downloading)) } },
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
                            catch (_: Exception) { error = nativeMessage(R.string.could_not_cancel_the_download) }
                        }
                    }
                }) { Text(nativeString(R.string.cancel_download)) }
            },
        )
    }
}


private fun transferTitle(phase: ModelTransferPhase?): String = when (phase) {
    ModelTransferPhase.QUEUED -> nativeString(R.string.download_queued, english = "Download queued")
    ModelTransferPhase.WAITING_FOR_NETWORK -> nativeString(R.string.waiting_for_network, english = "Waiting for network")
    ModelTransferPhase.PAUSED -> nativeString(R.string.download_paused, english = "Download paused")
    ModelTransferPhase.TRANSFERRING -> nativeString(R.string.downloading_model, english = "Downloading model")
    null -> nativeString(R.string.queuing_model_download, english = "Queuing model download")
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
            nativeString(R.string.value_of_value_value, modelByteSize(state.downloaded), modelByteSize(state.total), percent),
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
                Text(nativeString(R.string.allow_metered_data), style = MaterialTheme.typography.titleSmall)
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
        Text(nativeString(R.string.value_no_sign_in_required, name), style = MaterialTheme.typography.bodyMedium)
        Text(url, style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr))
    }
}

private fun signInMethod(auth: String): String =
    if (auth == "oauth") nativeString(R.string.oauth_sign_in, english = "OAuth sign-in") else nativeString(R.string.manual_bearer_token, english = "Manual Bearer token")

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
            nativeString(R.string.saved_model_settings_differ_from_the_reviewed),
            if (acknowledged) nativeString(R.string.using_the_saved_settings_for_this_setup)
            else nativeString(R.string.review_the_effective_model_and_settings_before),
            StatusTone.WARNING,
        )
        changes.forEach { model ->
            Text(nativeString(R.string.model_slot_value, model.slot), style = MaterialTheme.typography.labelMedium)
            Text(nativeString(R.string.reviewed_model_value, model.reviewedLabel))
            Text(nativeString(R.string.effective_model_value, model.effectiveLabel), style = MaterialTheme.typography.titleSmall)
            SelectionContainer {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (model.reviewedSha256 != model.effectiveSha256) {
                        Text(nativeString(R.string.reviewed_sha_256))
                        Text(model.reviewedSha256, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr))
                    }
                    Text(nativeString(R.string.effective_sha_256))
                    Text(model.effectiveSha256, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr))
                }
            }
            Text(nativeString(R.string.effective_source_value, model.source), style = MaterialTheme.typography.bodyMedium)
            if (model.changes.isNotEmpty()) Text(nativeString(R.string.reviewed_saved), style = MaterialTheme.typography.labelMedium)
            model.changes.forEach { change ->
                Text(nativeString(R.string.review_setting_change, change.label, change.reviewed, change.effective),
                    style = MaterialTheme.typography.bodyMedium)
            }
        }
        if (!acknowledged) PrimaryAction(nativeString(R.string.use_saved_model_settings), onAcknowledge, enabled = canAcknowledge)
        SecondaryAction(nativeString(R.string.restore_defaults), onRestore, enabled = canRestore)
    }
}
