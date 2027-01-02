package com.trollm.app

import android.content.ComponentName
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.app.Activity
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.core.view.WindowCompat
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.trollm.app.ui.EmbeddedEditorScreen
import com.trollm.app.ui.PersonalWorkspaceScreen
import com.trollm.app.ui.ConnectionsScreen
import com.trollm.app.ui.FlowListScreen
import com.trollm.app.ui.FrozenReplayScreen
import com.trollm.app.ui.GenieProfileScreen
import com.trollm.app.ui.InstallBundleScreen
import com.trollm.app.ui.MoraySourceScreen
import com.trollm.app.ui.RunScreen
import com.trollm.app.ui.ShareIntakeDialog
import com.trollm.app.ui.SingleFlowOption
import com.trollm.app.ui.SingleFlowSetupDialog
import com.trollm.app.ui.SummaryBenchmarkScreen
import com.trollm.app.ui.ThemeMode
import com.trollm.app.ui.TrollmTheme
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.FlowInfo
import uniffi.trollm_uniffi.RunPhaseApi

private val NavigationSaver = listSaver<AppNavigation, Any?>(
    save = { it.savedValues() }, restore = { AppNavigation.restore(it) },
)

class MainActivity : ComponentActivity() {
    private var notificationRun by mutableStateOf<String?>(null)
    private lateinit var incomingShares: IncomingShareViewModel
    private var notificationFrozen by mutableStateOf(false)
    private var notificationBenchmark by mutableStateOf(false)

    override fun onConfigurationChanged(newConfig: android.content.res.Configuration) {
        super.onConfigurationChanged(newConfig)
        NativeStrings.refresh(this)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        readEntryIntent(intent, acceptShare = true)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val runtime = RuntimeHolder.get(this)
        val history = RunHistory(this)
        val viewModels = ViewModelProvider(this)
        val runStarts = viewModels[RunStartViewModel::class.java]
        val frozenReplay = viewModels[FrozenReplayViewModel::class.java]
        incomingShares = viewModels[IncomingShareViewModel::class.java]
        readEntryIntent(intent, acceptShare = savedInstanceState == null)
        val modeStore = SingleFlowStore(this)
        val selectedAtCreation = notificationRun?.let { RunSelectionReceipt(it, null) } ?: history.selectedReceipt()
        val appearance = getSharedPreferences("appearance", MODE_PRIVATE)
        setContent {
            var themeMode by remember { mutableStateOf(ThemeMode.fromKey(appearance.getString("theme", null))) }
            val darkTheme = themeMode.isDark(isSystemInDarkTheme())
            LaunchedEffect(darkTheme) {
                WindowCompat.getInsetsController(window, window.decorView).apply {
                    isAppearanceLightStatusBars = !darkTheme
                    isAppearanceLightNavigationBars = !darkTheme
                }
            }
            TrollmTheme(darkTheme = darkTheme) {
                val keyboard = LocalSoftwareKeyboardController.current
                val runStates = rememberSaveableStateHolder()
                val scope = rememberCoroutineScope()
                var modeActive by remember { mutableStateOf(modeStore.configured()) }
                var modeSelection by remember { mutableStateOf(runCatching { modeStore.read() }.getOrNull()) }
                var modeReady by remember { mutableStateOf(false) }
                var modeError by remember { mutableStateOf<NativeMessage?>(null) }
                var showModeSetup by remember { mutableStateOf(false) }
                var modeOptions by remember { mutableStateOf<List<SingleFlowOption>?>(null) }
                var checkingMode by remember { mutableStateOf(false) }
                var ownerExitRequested by rememberSaveable { mutableStateOf(false) }
                val startRecord by runStarts.record.collectAsStateWithLifecycle()
                val incoming by incomingShares.notice.collectAsStateWithLifecycle()
                val staging by incomingShares.stage.collectAsStateWithLifecycle()
                val startInFlight = startRecord?.phase.let {
                    it == RunStartPhase.Pending || (it is RunStartPhase.Started && !it.acknowledged)
                }
                var navigation by rememberSaveable(stateSaver = NavigationSaver) {
                    mutableStateOf(selectedAtCreation?.let { AppNavigation.savedRun(it.runId) }
                        ?: AppNavigation())
                }
                fun navigate(next: AppNavigation) {
                    keyboard?.hide()
                    if (navigation.page == AppPage.FROZEN_REPLAY && next.page != AppPage.FROZEN_REPLAY) {
                        frozenReplay.open(null)
                    }
                    val previousKey = navigation.runScreenKey
                    if (previousKey != null && previousKey != next.runScreenKey) {
                        runStates.removeState(previousKey)
                    }
                    navigation = next
                    if (next.page == AppPage.LIBRARY) history.select(null)
                    else next.runId?.let(history::select)
                }
                val back = { if (!modeActive) navigate(navigation.back()) }
                val auth = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
                    if (ownerExitRequested && result.resultCode == Activity.RESULT_OK && modeActive) {
                        catchingOperation {
                            modeStore.clear()
                            modeReady = false
                            modeActive = false
                            modeSelection = null
                            modeError = null
                            navigate(AppNavigation())
                        }.onFailure { modeError = nativeMessage(R.string.single_flow_mode_could_not_be_closed) }
                    }
                    ownerExitRequested = false
                }
                LaunchedEffect(showModeSetup) {
                    if (!showModeSetup) return@LaunchedEffect
                    StarterFlows.ensureInstalled(applicationContext, runtime)
                    modeOptions = withContext(Dispatchers.IO) {
                        runtime.listFlows().mapNotNull { flow ->
                            catchingOperation {
                                SingleFlowOption(flow, runtime.flowInstallationSha256(flow.sha256),
                                    runtime.flowSetup(flow.sha256)?.let(FlowSetup::parse),
                                    runtime.flowUsesRemoteTools(flow.sha256))
                            }.getOrNull()
                        }
                    }
                }
                LaunchedEffect(modeActive, modeSelection?.installation) {
                    if (!modeActive) return@LaunchedEffect
                    modeReady = false
                    catchingOperation {
                        val selected = checkNotNull(modeSelection)
                        val recovered = withContext(Dispatchers.IO) {
                            check(runtime.flowInstallationSha256(selected.flow.sha256) == selected.installation)
                            check(deviceCredentialReady(this@MainActivity))
                            val candidate = if (selected.attempt == null) null else {
                                val candidates = selected.runId?.let(::listOf) ?: history.ids()
                                val matches = candidates.filter { id ->
                                    catchingOperation {
                                        runtime.androidRunAttempt(id) == selected.attempt &&
                                            runtime.androidRunInstallation(id) == selected.installation &&
                                            runtime.androidRunRemoteAllowed(id, selected.flow.sha256) == selected.allowRemote
                                    }.getOrDefault(false)
                                }
                                check(matches.size == 1) { nativeString(R.string.the_last_start_is_still_unconfirmed) }
                                matches.single()
                            }
                            candidate
                        }
                        if (recovered != null && recovered != selected.runId && modeActive) {
                            modeStore.save(selected.copy(runId = recovered))
                        }
                        val restoreDraft = selected.attempt == null && navigation.page == AppPage.FLOW &&
                            navigation.flow == selected.flow && navigation.runId == null &&
                            navigation.sourceInstallation == null && navigation.runScreenKey?.startsWith("flow:") == true
                        if (!restoreDraft) {
                            val key = "flow:${selected.attempt ?: UUID.randomUUID()}"
                            navigate(AppNavigation.flow(selected.flow, key).copy(runId = recovered))
                        }
                        modeReady = true
                    }.onFailure {
                        modeError = nativeMessage(R.string.the_selected_bundle_or_last_run_could)
                    }
                }
                fun openFrozen(selection: ModelCheckSelection?) {
                    if (modeActive) return
                    if (selection != null || navigation.page != AppPage.FROZEN_REPLAY) {
                        frozenReplay.open(selection)
                    }
                    navigate(navigation.frozenReplay(fromFlow = selection != null))
                }
                fun openCapturedReplay(runId: String, eventSeq: ULong) {
                    if (modeActive) return
                    frozenReplay.openCaptured(runId, eventSeq)
                    navigate(navigation.frozenReplay(fromFlow = true))
                }
                fun openFlow(
                    flow: FlowInfo, installation: String? = null, association: String? = null,
                    sharedDraft: ShareDraft? = null, personalInstallation: String? = null,
                ) {
                    if (modeActive && (modeSelection?.flow != flow || installation != null ||
                            navigation.runId != null || startInFlight)) return
                    // Opening a fresh setup is intentional navigation away from an earlier
                    // result. Keep a genuinely in-flight Start's durable receipt intact.
                    if (!modeActive && !startInFlight) history.select(null)
                    navigate(AppNavigation.flow(flow, "flow:${UUID.randomUUID()}", installation, association, personalInstallation)
                        .copy(sharedDraft = sharedDraft?.save()))
                }
                var noteSlot by remember(navigation.runScreenKey) { mutableStateOf<NoteSlot>(NoteSlot.Waiting) }
                val notice = incoming
                var shareTargets by remember(notice) { mutableStateOf<List<ShareTarget>?>(null) }
                LaunchedEffect(navigation.page, modeActive, modeReady) {
                    if (navigation.page == AppPage.IMPORT) return@LaunchedEffect
                    catchingOperation {
                        withContext(Dispatchers.IO) {
                            val enabled = (!modeActive || modeReady && modeSelection?.allowIncoming == true) &&
                                (if (modeActive) runtime.listFlows() else runtime.activeFlows()).any { flow ->
                                if (modeActive && flow != modeSelection?.flow) return@any false
                                catchingOperation {
                                    runtime.flowSetup(flow.sha256)?.let(FlowSetup::parse)
                                        ?.sharing?.receive?.any { "*/*" in it.mimeTypes } == true
                                }.getOrDefault(false)
                            }
                            val generic = ComponentName(applicationContext, "com.trollm.app.GenericFlowShare")
                            val typed = ComponentName(applicationContext, "com.trollm.app.TypedFlowShare")
                            val enabledState = PackageManager.COMPONENT_ENABLED_STATE_ENABLED
                            val disabledState = PackageManager.COMPONENT_ENABLED_STATE_DISABLED
                            val flags = PackageManager.DONT_KILL_APP
                            val genericState = if (enabled) enabledState else disabledState
                            val typedState = if (enabled) disabledState else enabledState
                            if (packageManager.getComponentEnabledSetting(generic) != genericState ||
                                packageManager.getComponentEnabledSetting(typed) != typedState) {
                                packageManager.setComponentEnabledSettings(listOf(
                                    PackageManager.ComponentEnabledSetting(generic, genericState, flags),
                                    PackageManager.ComponentEnabledSetting(typed, typedState, flags),
                                ))
                            }
                        }
                    }
                }
                LaunchedEffect(notice, modeActive, modeReady, navigation.runId) {
                    val share = notice?.share ?: return@LaunchedEffect
                    if (modeActive && (!modeReady || modeSelection?.allowIncoming != true || navigation.runId != null ||
                            runCatching { modeStore.read()?.attempt != null }.getOrDefault(true))) {
                        shareTargets = emptyList()
                        return@LaunchedEffect
                    }
                    catchingOperation {
                        StarterFlows.ensureInstalled(applicationContext, runtime)
                        withContext(Dispatchers.IO) {
                            (if (modeActive) runtime.listFlows() else runtime.activeFlows()).flatMap { flow ->
                                if (modeActive && flow != modeSelection?.flow) return@flatMap emptyList()
                                catchingOperation scanFlow@{
                                    val options = runtime.flowSetup(flow.sha256)?.let {
                                        FlowSetup.parse(it).shareOptions(flow, share)
                                    }.orEmpty()
                                    if (options.isEmpty()) return@scanFlow emptyList<ShareTarget>()
                                    val installation = runtime.flowInstallationSha256(flow.sha256)
                                    val remote = (!modeActive || modeSelection?.allowRemote == true) &&
                                        runtime.flowUsesRemoteTools(flow.sha256)
                                    options.map { it.copy(installation = installation, usesRemote = remote) }
                                }.getOrDefault(emptyList())
                            }
                        }
                    }.onSuccess { shareTargets = it }.onFailure { shareTargets = emptyList() }
                }
                val visibleShare = navigation.sharedDraft?.let { runCatching { ShareDraft.restore(it) }.getOrNull() }
                LaunchedEffect(visibleShare?.filesId) {
                    incomingShares.keepVisibleDraft(applicationContext, visibleShare?.filesId)
                }
                LaunchedEffect(staging) {
                    val ready = staging as? IncomingShareViewModel.Stage.Ready ?: return@LaunchedEffect
                    incomingShares.openStaged(ready)?.let { openFlow(ready.flow, sharedDraft = it) }
                }
                LaunchedEffect(Unit) {
                    if (modeActive) return@LaunchedEffect
                    val restored = navigation.reconcileSelectedRun(selectedAtCreation?.runId, selectedAtCreation?.screenKey)
                    if (restored != navigation) navigate(restored)
                }
                LaunchedEffect(notificationRun) {
                    notificationRun?.let {
                        if (!modeActive) navigate(AppNavigation.savedRun(it))
                        notificationRun = null
                    }
                }
                LaunchedEffect(notificationFrozen) {
                    if (notificationFrozen) {
                        openFrozen(null)
                        notificationFrozen = false
                    }
                }
                val contribution = remember { BenchController.get(applicationContext) }
                val benchReturn by contribution.returnRequested.collectAsStateWithLifecycle()
                LaunchedEffect(benchReturn) {
                    if (benchReturn) {
                        if (mayNavigateToBench(navigation.page, modeActive, startInFlight || showModeSetup || notice != null)) {
                            navigate(AppNavigation(page = AppPage.BENCHMARK))
                        }
                        contribution.consumeReturn()
                    }
                }
                LaunchedEffect(notificationBenchmark) {
                    if (notificationBenchmark) {
                        if (!modeActive && !startInFlight) navigate(AppNavigation(page = AppPage.BENCHMARK))
                        notificationBenchmark = false
                    }
                }
                LaunchedEffect(navigation.runId, startRecord) {
                    val record = startRecord
                    val started = record?.phase as? RunStartPhase.Started
                    if (record != null && started?.result?.runId == navigation.runId && navigation.runId != null) {
                        runStarts.acknowledge(record.screenKey, checkNotNull(navigation.runId))
                    }
                }
                BackHandler(modeActive || navigation.page != AppPage.LIBRARY) { back() }
                Column(Modifier.fillMaxSize()) {
                    if (modeActive) {
                        Row(Modifier.fillMaxWidth().statusBarsPadding().padding(horizontal = 12.dp)) {
                            TextButton(
                                enabled = !startInFlight && !checkingMode,
                                onClick = {
                                    ownerExitRequested = catchingOperation {
                                        requestOwnerCredential(this@MainActivity, auth)
                                    }.getOrDefault(false)
                                    if (!ownerExitRequested) modeError = nativeMessage(R.string.set_a_device_screen_lock_in_android)
                                },
                            ) { Text(nativeString(R.string.owner_exit)) }
                        }
                        if (modeError != null) Text(checkNotNull(modeError).text(), Modifier.padding(horizontal = 20.dp))
                    }
                    if (!modeActive || modeReady && navigation.page == AppPage.FLOW &&
                        navigation.flow == modeSelection?.flow && navigation.sourceInstallation == null) when (navigation.page) {
                    AppPage.MORAY -> MoraySourceScreen(runtime, onOpen = { saved ->
                        val installed = saved.getJSONObject("installation")
                        openFlow(
                            FlowInfo(sha256 = installed.getString("flowSha256"),
                                id = installed.getString("flowId"), version = installed.getLong("flowVersion").toUInt()),
                            installed.getString("installationSha256"), saved.toString(),
                        )
                    }, onBack = back)
                    AppPage.PERSONAL_WORKSPACE -> PersonalWorkspaceScreen(runtime, onOpen = { flow, pin -> openFlow(flow, personalInstallation = pin) }, onBack = back)
                    AppPage.EDITOR -> EmbeddedEditorScreen(runtime, navigation.editorFlowSha, navigation.editorInstallation,
                        darkTheme, onOpen = { flow, pin -> openFlow(flow, personalInstallation = pin) }, onBack = back)
                    AppPage.GENIE_PROFILE -> GenieProfileScreen(onBack = back)
                    AppPage.FROZEN_REPLAY -> FrozenReplayScreen(frozenReplay, onBack = back)
                    AppPage.BENCHMARK -> SummaryBenchmarkScreen(onBack = back)
                    AppPage.CONNECTIONS -> ConnectionsScreen(
                        onBack = back,
                        initialServer = navigation.connectionServer,
                        initialEndpoint = navigation.connectionEndpoint,
                    )
                    AppPage.IMPORT -> InstallBundleScreen(runtime = runtime, onDone = back,
                        onOpen = { openFlow(it) })
                    AppPage.FLOW -> {
                        val screen = navigation
                        val key = checkNotNull(screen.runScreenKey)
                        runStates.SaveableStateProvider(key) {
                            RunScreen(
                                runtime = runtime,
                                flow = screen.flow,
                                existingRunId = screen.runId,
                                runScreenKey = key,
                                runStartViewModel = runStarts,
                                sourceInstallation = screen.sourceInstallation,
                                sourceAssociation = screen.sourceAssociation,
                                personalInstallation = screen.personalInstallation,
                                sharedDraft = visibleShare,
                                registerNoteEditor = { noteSlot = it },
                                notePicker = incomingShares.picker,
                                onPickNote = if (!modeActive || modeSelection?.allowIncoming == true) {
                                    { uri, target -> incomingShares.chooseNote(applicationContext, runtime, uri, target, key) }
                                } else null,
                                operatorInstallation = modeSelection?.installation.takeIf { modeActive },
                                operatorShare = modeActive && modeSelection?.allowOutgoing == true,
                                operatorRemoteAllowed = modeSelection?.allowRemote.takeIf { modeActive },
                                onStartAnother = if (modeActive) {
                                    {
                                        if (!checkingMode) {
                                            checkingMode = true
                                            scope.launch {
                                                try {
                                                    val selected = withContext(Dispatchers.IO) {
                                                        val current = checkNotNull(modeStore.read())
                                                        val id = checkNotNull(screen.runId)
                                                        val status = runtime.pollStatus(id)
                                                        check(!status.workerActive && (status.phase is RunPhaseApi.Succeeded ||
                                                            status.phase is RunPhaseApi.Failed))
                                                        check(runtime.androidRunAttempt(id) == current.attempt)
                                                        check(runtime.androidRunInstallation(id) == current.installation)
                                                        check(runtime.androidRunRemoteAllowed(id, current.flow.sha256) == current.allowRemote)
                                                        check(runtime.flowInstallationSha256(current.flow.sha256) == current.installation)
                                                        check(deviceCredentialReady(this@MainActivity))
                                                        current.copy(attempt = null, runId = null).also(modeStore::save)
                                                    }
                                                    modeSelection = selected
                                                    modeError = null
                                                    history.select(null)
                                                    navigate(AppNavigation.flow(selected.flow, "flow:${UUID.randomUUID()}"))
                                                } catch (failure: Exception) {
                                                    modeError = nativeMessage(R.string.could_not_prepare_a_fresh_session_ask)
                                                } finally { checkingMode = false }
                                            }
                                        }
                                    }
                                } else null,
                                onRunStarted = { id ->
                                    // Keep the composition key and startup diagnostics. A
                                    // later notification must not be replaced by an old callback.
                                    if (navigation.runScreenKey == key && navigation.page == AppPage.FLOW) {
                                        navigate(navigation.started(id))
                                        runStarts.acknowledge(key, id)
                                    }
                                },
                                onBack = back,
                                onFrozenReplay = if (modeActive) null else ::openFrozen,
                                onCapturedReplay = ::openCapturedReplay,
                                onEditRevision = if (modeActive) null else { root, pin ->
                                    if (!modeActive && !startInFlight && navigation.runId == screen.runId) {
                                        navigate(screen.editRevision(root, pin))
                                    }
                                },
                                onOpenConnection = { server, endpoint ->
                                    if (!modeActive) navigate(navigation.connections(server, endpoint))
                                },
                            )
                        }
                    }
                    AppPage.LIBRARY -> FlowListScreen(
                        runtime = runtime,
                        themeMode = themeMode,
                        onChooseTheme = { selected ->
                            themeMode = selected
                            appearance.edit().putString("theme", selected.key).apply()
                        },
                        runIds = history.ids(),
                        onOpenRun = { navigate(AppNavigation.savedRun(it)) },
                        onRunFlow = { openFlow(it) },
                        onSingleFlow = {
                            modeError = null
                            showModeSetup = true
                        },
                        onInstall = { navigate(AppNavigation(page = AppPage.IMPORT)) },
                        onCreateFlow = { navigate(AppNavigation.editor()) },
                        onPersonalWorkspace = { navigate(AppNavigation(page = AppPage.PERSONAL_WORKSPACE)) },
                        onEditRevision = { root, pin -> navigate(AppNavigation.editor(root, pin)) },
                        onMoray = { navigate(AppNavigation(page = AppPage.MORAY)) },
                        onConnections = { navigate(navigation.connections()) },
                        onFrozenReplay = { openFrozen(null) },
                        onBenchmark = { navigate(AppNavigation(page = AppPage.BENCHMARK)) },
                        onGenieProfile = if (BuildConfig.DIAGNOSTIC) {
                            { navigate(AppNavigation(page = AppPage.GENIE_PROFILE)) }
                        } else null,
                    )
                }
                }
                if (showModeSetup && !modeActive) {
                    SingleFlowSetupDialog(modeOptions, deviceCredentialReady(this@MainActivity),
                        modeError?.text(),
                        onSelect = { selected ->
                            if (!checkingMode) {
                                checkingMode = true
                                scope.launch {
                                    catchingOperation {
                                        check(!startInFlight && startRecord?.phase !is RunStartPhase.Unconfirmed)
                                        check(staging == null)
                                        check(!FrozenReplayLaunch.startInFlight)
                                        withContext(Dispatchers.IO) {
                                            check(runtime.flowInstallationSha256(selected.flow.sha256) == selected.installation)
                                            check(deviceCredentialReady(this@MainActivity))
                                            SelectedNativeLauncher.withIdleLauncher {
                                                check(UnconfirmedForeground.reconcileBeforeStart(runtime))
                                                check(!runtime.hasActiveRun())
                                                modeStore.save(selected)
                                            }
                                        }
                                        showModeSetup = false
                                        modeSelection = selected
                                        modeReady = false
                                        modeActive = true
                                        modeError = null
                                        notice?.let(incomingShares::dismiss)
                                    }.onFailure {
                                        modeError = nativeMessage(R.string.finish_or_review_the_previous_run_and)
                                    }
                                    checkingMode = false
                                }
                            }
                        },
                        onDismiss = { if (!checkingMode) { showModeSetup = false; modeError = null } },
                    )
                }
                if (notice != null && !startInFlight && !showModeSetup &&
                    (!modeActive || modeReady && modeSelection?.allowIncoming == true)) {
                    ShareIntakeDialog(
                        incoming = notice.share,
                        matches = shareTargets,
                        stage = staging,
                        delivery = (staging as? IncomingShareViewModel.Stage.NotePreview)
                            ?.delivery(navigation.noteDraftKey, noteSlot),
                        onConfirmNote = confirm@{ preview ->
                            if (incomingShares.stage.value !== preview || incomingShares.notice.value !== notice) return@confirm
                            val target = preview.target
                            val slot = noteSlot
                            when (preview.delivery(navigation.noteDraftKey, slot)) {
                                NoteDelivery.REPLACE -> (slot as NoteEditor).applyText(preview.value)
                                NoteDelivery.NEW -> openFlow(target.flow, sharedDraft = ShareDraft(
                                    target.mapping.input, preview.value, installation = target.installation))
                                NoteDelivery.WAIT, NoteDelivery.CHANGED -> return@confirm
                            }
                            incomingShares.dismiss(notice)
                        },
                        onSelect = select@{ target ->
                            if (incomingShares.notice.value !== notice || incomingShares.stage.value != null) return@select
                            val text = target.text
                            if (text != null) {
                                openFlow(target.flow, sharedDraft = ShareDraft(target.mapping.input, text,
                                    installation = target.installation))
                                incomingShares.dismiss(notice)
                            } else if (target.readsNote) {
                                val draft = navigation.noteDraftFor(target.flow.sha256)
                                if (!modeActive && draft != null && draft != navigation) navigate(draft)
                                incomingShares.stageNote(applicationContext, runtime, notice, target, draft?.noteDraftKey)
                            } else {
                                incomingShares.stageFiles(applicationContext, runtime, notice, target)
                            }
                        },
                        onDismiss = { incomingShares.dismiss(notice) },
                    )
                }

            }
        }
    }

    private fun readEntryIntent(intent: Intent, acceptShare: Boolean) {
        val store = SingleFlowStore(this)
        val restricted = store.configured()
        if (intent.action == Intent.ACTION_VIEW && intent.dataString?.substringBefore('?') == BENCH_REDIRECT) {
            // A browser return carries only a one-time code. Remove it from
            // this activity even when single-flow mode forbids the handoff.
            val link = intent.dataString
            intent.data = null
            if (!restricted && link != null && link.length <= 8192) {
                BenchController.get(this).returnFromBrowser(link)
            }
            return
        }
        if (!restricted) {
            SelectedNativeLauncher.accept(this, intent)
            readNotification(intent)
        } else {
            notificationRun = null
            notificationFrozen = false
            notificationBenchmark = false
            intent.removeExtra(SummaryBenchmarkService.EXTRA_OPEN_BENCHMARK)
            intent.removeExtra(RunService.EXTRA_RUN_ID)
            intent.removeExtra(RunService.EXTRA_FROZEN_REPLAY)
        }
        if (acceptShare && (!restricted || runCatching { store.read()?.allowIncoming == true }.getOrDefault(false))) {
            incomingShares.receive(this, intent)
        }
    }

    private fun readNotification(intent: Intent) {
        notificationBenchmark = intent.getBooleanExtra(SummaryBenchmarkService.EXTRA_OPEN_BENCHMARK, false)
        intent.removeExtra(SummaryBenchmarkService.EXTRA_OPEN_BENCHMARK)
        notificationRun = intent.getStringExtra(RunService.EXTRA_RUN_ID)?.takeIf(RunIdentity::valid)
        notificationFrozen = intent.getBooleanExtra(RunService.EXTRA_FROZEN_REPLAY, false)
        intent.removeExtra(RunService.EXTRA_RUN_ID)
        intent.removeExtra(RunService.EXTRA_FROZEN_REPLAY)
    }
}
