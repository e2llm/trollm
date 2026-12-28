package com.trollm.app.ui

import android.content.Intent
import android.provider.Settings

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.LayoutDirection
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.trollm.app.BENCHMARK_DEADLINES_MS
import com.trollm.app.BENCHMARK_RESULTS_SPACE
import com.trollm.app.BENCHMARK_WORKLOAD_SIZE
import com.trollm.app.BenchController
import com.trollm.app.BenchIssue
import com.trollm.app.BenchmarkAttempt
import com.trollm.app.BenchmarkOutcome
import com.trollm.app.BenchmarkPause
import com.trollm.app.BuildConfig
import com.trollm.app.R
import com.trollm.app.RuntimeHolder
import com.trollm.app.SummaryBenchmarkCampaign
import com.trollm.app.SummaryBenchmarkHistory
import com.trollm.app.SummaryBenchmarkLauncher
import com.trollm.app.SummaryBenchmarkPreflight
import com.trollm.app.SummaryBenchmarkPreparation
import com.trollm.app.SummaryBenchmarkProfile
import com.trollm.app.SummaryBenchmarkRequest
import com.trollm.app.SummaryBenchmarkSafety
import com.trollm.app.SummaryBenchmarkStorage
import com.trollm.app.benchDigest
import com.trollm.app.benchmarkByteQuantity
import com.trollm.app.currentBenchmarkBuild
import com.trollm.app.currentBenchmarkDevice
import com.trollm.app.isolateDisplayValue
import com.trollm.app.modelByteSize
import com.trollm.app.modelDownloadFraction
import com.trollm.app.nativeString
import com.trollm.app.readBenchmarkHistory
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.SummaryBenchmarkCleanup
import uniffi.trollm_uniffi.SummaryBenchmarkCleanupReason

@Composable
internal fun SummaryBenchmarkScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val rtl = LocalLayoutDirection.current == LayoutDirection.Rtl
    fun displaySize(bytes: Long) = isolateDisplayValue(modelByteSize(bytes), rtl)
    val scope = rememberCoroutineScope()
    val withModelWarning = rememberModelWarning()
    val (notificationsEnabled, _) = rememberRunNotifications()
    val worker by SummaryBenchmarkLauncher.worker.collectAsStateWithLifecycle()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val contribution = remember(context.applicationContext) { BenchController.get(context) }
    val handoff by contribution.state.collectAsStateWithLifecycle()
    val storage = remember(context.applicationContext) { SummaryBenchmarkStorage.get(context) }
    var profile by remember { mutableStateOf<SummaryBenchmarkProfile?>(null) }
    var available by remember { mutableStateOf(false) }
    var message by rememberSaveable { mutableStateOf<Int?>(null) }
    var selectedId by rememberSaveable { mutableStateOf<String?>(null) }
    var creatingNew by rememberSaveable { mutableStateOf(false) }
    var deadline by rememberSaveable { mutableLongStateOf(60_000L) }
    var allowMetered by rememberSaveable { mutableStateOf(false) }
    var pendingExport by rememberSaveable { mutableStateOf<String?>(null) }
    var pendingExportUri by rememberSaveable { mutableStateOf<String?>(null) }
    var pendingExportDigest by rememberSaveable { mutableStateOf<String?>(null) }
    var historyOpen by remember { mutableStateOf(false) }
    var deleteId by rememberSaveable { mutableStateOf<String?>(null) }
    var reply by remember { mutableStateOf<String?>(null) }
    var cleanupPreview by remember { mutableStateOf<SummaryBenchmarkCleanup?>(null) }
    var cleanupResult by remember { mutableStateOf<SummaryBenchmarkCleanup?>(null) }
    var saved by remember { mutableStateOf(SummaryBenchmarkHistory(emptyList(), emptyList())) }
    val history = saved.campaigns
    var refresh by remember { mutableLongStateOf(0L) }
    var historyLoaded by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var safety by remember { mutableStateOf<SummaryBenchmarkSafety?>(null) }
    var nativeBusy by remember { mutableStateOf(false) }
    var preflight by remember { mutableStateOf<Map<String, BenchmarkOutcome?>>(emptyMap()) }
    val build = remember { runCatching { currentBenchmarkBuild() }.getOrNull() }
    val device = remember { runCatching { currentBenchmarkDevice(context) }.getOrNull() }

    LaunchedEffect(Unit) {
        runCatching {
            withContext(Dispatchers.IO) {
                val runtime = RuntimeHolder.get(context)
                val pinned = SummaryBenchmarkProfile.parse(runtime.summaryBenchmarkProfileJson())
                pinned to (runtime.summaryBenchmarkAvailable() && BuildConfig.BITNET_I2S && !BuildConfig.DIAGNOSTIC && build != null && device != null)
            }
        }.onSuccess { (pinned, supported) -> profile = pinned; available = supported }
            .onFailure { message = R.string.benchmark_worker_error }
    }

    LaunchedEffect(contribution) { contribution.restore() }
    LaunchedEffect(handoff.review) {
        handoff.review?.let { review ->
            selectedId = review.campaign.id
            creatingNew = false
        }
    }

    val pinned = profile
    val preparation = remember(pinned, context.applicationContext) {
        pinned?.let { SummaryBenchmarkPreparation.get(context, it) }
    }
    val prepared = preparation?.state?.collectAsStateWithLifecycle()?.value
    LaunchedEffect(preparation, available, lifecycle, handoff.open, worker.active, refresh) {
        if (handoff.open && !worker.active) return@LaunchedEffect
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            // Inspect the file store once on entry and on explicit changes.
            // Download batches monitor themselves. Only restored transfers
            // need repeated inspection from the screen.
            if (available && !SummaryBenchmarkLauncher.active) preparation?.refresh()
            while (true) {
                withContext(Dispatchers.IO) {
                    SummaryBenchmarkSafety.read(context) to runCatching { RuntimeHolder.get(context).hasActiveRun() }.getOrDefault(true)
                }.let { (observed, running) -> safety = observed; nativeBusy = running }
                delay(2_000)
                if (available && !SummaryBenchmarkLauncher.active &&
                    preparation?.state?.value?.models?.values?.any { it.downloading } == true) preparation.refresh()
            }
        }
    }

    // The worker publishes committed campaign snapshots. During a measured
    // call the UI avoids rereading all archived campaign journals.
    LaunchedEffect(pinned, worker.active, worker.campaignId, refresh) {
        if (pinned == null) return@LaunchedEffect
        historyLoaded = false
        val loaded = withContext(Dispatchers.IO) {
            if (worker.active) readBenchmarkHistory(listOfNotNull(worker.campaignId)) { id -> storage.read(id, pinned) }
            else SummaryBenchmarkLauncher.whenIdle { storage.history(pinned) } ?: return@withContext null
        } ?: return@LaunchedEffect
        saved = loaded
        historyLoaded = true
        if (worker.active && worker.campaignId != null) {
            selectedId = worker.campaignId
            creatingNew = false
        } else if (!worker.active) {
            selectedId = loaded.selection(selectedId, creatingNew)
        }
    }

    LaunchedEffect(pinned, if (worker.preflight) worker.change else 0L) {
        if (pinned != null && build != null) preflight = withContext(Dispatchers.IO) {
            runCatching { SummaryBenchmarkPreflight(context, build).read(pinned, worker.active && worker.preflight) }
                .getOrDefault(emptyMap())
        }
    }

    val selected = worker.campaign?.takeIf { it.id == selectedId } ?: history.firstOrNull { it.id == selectedId }
    val currentBuildMatches = selected == null || selected.build == build && selected.device == device
    val modelsReady = pinned != null && prepared?.paths?.keys == pinned.models.keys
    val conditionsReady = safety?.let { it.pauseReason() == null } == true
    val canStart = available && modelsReady && prepared?.space?.enough == true && conditionsReady &&
        !worker.active && !nativeBusy && prepared.batch == false && prepared.verifying == null && !busy &&
        historyLoaded && !saved.inventoryFailed && saved.unsaved.isEmpty() && !handoff.busy && pendingExport == null

    fun start(preflightOnly: Boolean) {
        if (!canStart || busy) return
        withModelWarning {
            if (busy || SummaryBenchmarkLauncher.active) return@withModelWarning
            busy = true
            scope.launch {
                var preparingJournal = !preflightOnly
                try {
                    val request = withContext(Dispatchers.IO) {
                        val id = if (preflightOnly) null else {
                            val active = if (selected == null) {
                                checkNotNull(SummaryBenchmarkLauncher.whenIdle {
                                    storage.create(SummaryBenchmarkCampaign.create(checkNotNull(build), checkNotNull(device), deadline), pinned)
                                })
                            } else {
                                require(currentBuildMatches && !selected.complete && !selected.attemptLimitReached)
                                checkNotNull(SummaryBenchmarkLauncher.whenIdle { storage.recover(selected.id, pinned) })
                            }
                            active.id
                        }
                        SummaryBenchmarkRequest(id, prepared.paths)
                    }
                    preparingJournal = false
                    if (request.campaignId != null) {
                        selectedId = request.campaignId
                        creatingNew = false
                    }
                    message = null
                    SummaryBenchmarkLauncher.launch(context, request)
                } catch (_: Exception) {
                    message = if (preparingJournal) R.string.benchmark_storage_error else R.string.benchmark_start_error
                    refresh++
                } finally { busy = false }
            }
        }
    }

    val save = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/json") }) { uri ->
        pendingExportUri = uri?.toString()
        if (uri == null) {
            pendingExport = null
            pendingExportDigest = null
        }
    }
    LaunchedEffect(pinned, pendingExportUri) {
        val id = pendingExport
        val uri = pendingExportUri?.let(android.net.Uri::parse)
        if (id != null && uri != null && pinned != null) {
            busy = true
            message = try {
                withContext(Dispatchers.IO) {
                    val campaign = checkNotNull(SummaryBenchmarkLauncher.whenIdle { storage.snapshot(id, pinned) })
                    val bytes = campaign.exportBytes()
                    check(benchDigest(bytes) == pendingExportDigest)
                    context.contentResolver.openOutputStream(uri, "w")?.use { it.write(bytes) }
                        ?: error("Cannot open output")
                }
                R.string.benchmark_export_ok
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) { R.string.benchmark_export_error }
            pendingExport = null
            pendingExportUri = null
            pendingExportDigest = null
            busy = false
        }
    }

    fun export(campaign: SummaryBenchmarkCampaign) {
        if (busy || pendingExport != null || SummaryBenchmarkLauncher.active) return
        busy = true
        scope.launch {
            try {
                pendingExportDigest = withContext(Dispatchers.IO) { benchDigest(campaign.exportBytes()) }
                pendingExport = campaign.id
                save.launch("summary-30-${campaign.id}.json")
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                pendingExport = null
                pendingExportDigest = null
                message = R.string.benchmark_export_error
            } finally {
                busy = false
            }
        }
    }

    if (handoff.open && !worker.active) {
        BenchContributionScreen(handoff, contribution, history)
        return
    }

    deleteId?.let { id ->
        AlertDialog(onDismissRequest = { deleteId = null },
            title = { Text(stringResource(R.string.benchmark_campaign_delete_title)) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text(id)
                    Text(stringResource(R.string.benchmark_campaign_delete_message))
                    Text(stringResource(R.string.benchmark_delete_transfer))
                }
            },
            confirmButton = { TextButton(onClick = {
                deleteId = null
                scope.launch {
                    busy = true
                    runCatching {
                        contribution.deleteCampaign(id)
                    }.onFailure { message = R.string.benchmark_storage_error }
                        .onSuccess { if (selectedId == id) selectedId = null }
                    refresh++
                    busy = false
                }
            }) { Text(stringResource(R.string.benchmark_replace_campaign)) } },
            dismissButton = { TextButton(onClick = { deleteId = null }) { Text(stringResource(R.string.benchmark_cancel)) } },
        )
    }
    reply?.let { value ->
        AlertDialog(onDismissRequest = { reply = null }, title = { Text(stringResource(R.string.benchmark_local_reply)) },
            text = {
                Column(Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState())) {
                    SelectionContainer { Text(value) }
                    ReportAnswerAction(value)
                }
            },
            confirmButton = { TextButton(onClick = { reply = null }) { Text(stringResource(R.string.benchmark_back)) } },
        )
    }

    cleanupPreview?.let { preview ->
        val eligible = preview.eligibleConfigIds.toSet()
        val modelLabels = pinned?.models.orEmpty()
        AlertDialog(
            onDismissRequest = { cleanupPreview = null },
            title = { Text(stringResource(R.string.benchmark_cleanup_models)) },
            text = {
                Column(Modifier.heightIn(max = 360.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (eligible.isNotEmpty()) {
                        Text(stringResource(R.string.benchmark_cleanup_body))
                        eligible.forEach { id -> Text(modelLabels.getValue(id).label) }
                        Text(stringResource(R.string.benchmark_cleanup_bytes, displaySize(eligible.sumOf { modelLabels.getValue(it).sizeBytes })))
                    }
                    if (preview.reason != SummaryBenchmarkCleanupReason.AVAILABLE || preview.retainedConfigIds.isNotEmpty()) {
                        Text(stringResource(preview.cleanupReasonRes()))
                    }
                }
            },
            confirmButton = {
                if (eligible.isNotEmpty() && preview.reason == SummaryBenchmarkCleanupReason.AVAILABLE) {
                    TextButton(onClick = {
                        cleanupPreview = null
                        busy = true
                        scope.launch {
                            try {
                                cleanupResult = preparation?.cleanup(eligible)
                            } catch (_: Exception) { message = R.string.benchmark_cleanup_error }
                            finally { preparation?.refresh(); busy = false }
                        }
                    }) { Text(stringResource(R.string.benchmark_cleanup_confirm)) }
                }
            },
            dismissButton = { TextButton(onClick = { cleanupPreview = null }) { Text(stringResource(R.string.benchmark_cancel)) } },
        )
    }

    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            ScreenHeader(stringResource(R.string.benchmark_title), onBack, icon = R.drawable.ic_chip)
            Text(stringResource(R.string.benchmark_description))
            Text(stringResource(R.string.benchmark_profile), style = MaterialTheme.typography.bodySmall)
            message?.let { Text(stringResource(it), Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
            if (!handoff.open && handoff.issue == BenchIssue.STORAGE) {
                Text(stringResource(R.string.benchmark_auth_storage_error), Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            }
        }
        if (!worker.active) item {
            if (worker.preflight || selected == null) worker.pauseReason?.let {
                Text(stringResource(it.labelRes()), Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            }
            SecondaryAction(stringResource(R.string.benchmark_access), { contribution.open() }, enabled = !busy && !handoff.busy)
        }
        if (!worker.active && historyLoaded) item {
            if (saved.inventoryFailed) Text(stringResource(R.string.benchmark_storage_error))
            saved.campaigns.firstOrNull { it.id in saved.unsaved && it.id != selectedId }?.let { unsaved ->
                Text(stringResource(R.string.benchmark_results_unsaved), Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                SecondaryAction(campaignLabel(unsaved), { selectedId = unsaved.id; creatingNew = false }, enabled = !busy)
            }
            Text(saved.retainedBytes?.let { stringResource(R.string.benchmark_retained, displaySize(it)) }
                ?: stringResource(R.string.benchmark_retained_unknown), style = MaterialTheme.typography.bodySmall)
        }
        if (saved.count > 0) item {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                SectionHeading(stringResource(R.string.benchmark_history))
                SecondaryAction(selected?.let { campaignLabel(it) } ?: stringResource(R.string.benchmark_new_campaign),
                    onClick = { historyOpen = true }, enabled = !worker.active && !busy)
                DropdownMenu(historyOpen, onDismissRequest = { historyOpen = false }) {
                    history.forEach { campaign ->
                        DropdownMenuItem(text = { Text(campaignLabel(campaign)) }, onClick = {
                            selectedId = campaign.id; creatingNew = false; historyOpen = false
                        })
                    }
                    DropdownMenuItem(text = { Text(stringResource(R.string.benchmark_new_campaign)) }, onClick = {
                        selectedId = null; creatingNew = true; historyOpen = false
                    }, enabled = !saved.full && saved.unsaved.isEmpty() && !saved.inventoryFailed)
                }
                if (saved.full) Text(stringResource(R.string.benchmark_campaign_limit))
            }
        }
        if (!worker.active) items(saved.unreadable, key = { "unreadable:$it" }) { id ->
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(stringResource(R.string.benchmark_storage_error))
                    Text(id, style = MaterialTheme.typography.bodySmall)
                    SecondaryAction(stringResource(R.string.benchmark_delete_campaign), { deleteId = id },
                        enabled = !busy, destructive = true)
                }
            }
        }
        if (worker.active || selected != null) item {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (worker.preflight && worker.active) {
                        Text(worker.call?.let { stringResource(R.string.benchmark_checking_models, it) }
                            ?: stringResource(R.string.benchmark_notification_starting), style = MaterialTheme.typography.titleMedium)
                    } else if (selected != null) {
                        val finished = selected.finishedCells
                        Text(stringResource(if (selected.complete) R.string.benchmark_finished else if (worker.active) R.string.benchmark_active else R.string.benchmark_paused),
                            style = MaterialTheme.typography.titleMedium)
                        Text(stringResource(R.string.benchmark_progress, finished), Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                        LinearProgressIndicator(progress = { finished.toFloat() / BENCHMARK_WORKLOAD_SIZE }, Modifier.fillMaxWidth())
                        if (worker.active) {
                            val cell = pinned?.schedule?.getOrNull((worker.call ?: selected.nextNumber) - 1)
                            cell?.let { Text(nativeString(R.string.benchmark_current, it.number, it.configId, it.taskId)) }
                        }
                        Text(stringResource(R.string.benchmark_missing_cells, BENCHMARK_WORKLOAD_SIZE - finished))
                        val attempts = selected.attempts
                        Text(stringResource(R.string.benchmark_counts, attempts.count { it.outcome == BenchmarkOutcome.COMPLETED },
                            attempts.count { it.outcome == BenchmarkOutcome.TIMEOUT }, attempts.count { it.outcome == BenchmarkOutcome.FAILED }))
                        Text(stringResource(R.string.benchmark_interrupted_counts, attempts.count { it.outcome == BenchmarkOutcome.BLOCKED },
                            attempts.count { it.outcome == BenchmarkOutcome.INTERRUPTED }))
                    }
                    val pause = if (!worker.preflight && worker.campaignId == selected?.id) worker.pauseReason else null
                    if (!worker.active) (pause ?: selected?.pause)?.let { Text(stringResource(it.labelRes())) }
                    if (worker.active) {
                        if (worker.pausing) Text(stringResource(R.string.benchmark_pending_stop),
                            Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                        PrimaryAction(stringResource(if (worker.pausing) R.string.benchmark_pausing else R.string.benchmark_pause),
                            { SummaryBenchmarkLauncher.pause() }, enabled = !worker.pausing, icon = R.drawable.ic_pause)
                    }
                    if (selected != null && !worker.active && historyLoaded) {
                        if (!currentBuildMatches) Text(stringResource(R.string.benchmark_retry_build))
                        if (selected.id in saved.unsaved && pinned != null) {
                            Text(stringResource(R.string.benchmark_results_unsaved), Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                            PrimaryAction(stringResource(R.string.benchmark_save_again), {
                                busy = true
                                scope.launch {
                                    try {
                                        withContext(Dispatchers.IO) {
                                            checkNotNull(SummaryBenchmarkLauncher.whenIdle {
                                                storage.retrySave(selected.id, pinned)
                                                SummaryBenchmarkLauncher.saved(selected.id)
                                            })
                                        }
                                        message = null
                                    } catch (_: Exception) { message = R.string.benchmark_results_unsaved }
                                    finally { refresh++; busy = false }
                                }
                            }, enabled = !busy)
                        }
                        BenchmarkDeviceDetails(selected.device)
                        SecondaryAction(stringResource(R.string.benchmark_compare_contribute), { contribution.open(selected) },
                            enabled = !busy && !handoff.busy && selected.pending == null && selected.id !in saved.unsaved &&
                                selected.attempts.isNotEmpty())
                        SecondaryAction(stringResource(R.string.benchmark_export), { export(selected) },
                            enabled = !busy && pendingExport == null && selected.pending == null, icon = R.drawable.ic_download)
                        Text(stringResource(R.string.benchmark_export_note), style = MaterialTheme.typography.bodySmall)
                        SecondaryAction(stringResource(R.string.benchmark_delete_campaign), { deleteId = selected.id }, enabled = !busy, destructive = true)
                    }
                }
            }
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(stringResource(R.string.benchmark_safety))
                safety?.batteryPercent?.let { Text(stringResource(R.string.benchmark_battery, it)) }
                safety?.thermalStatus?.let { Text(stringResource(R.string.benchmark_thermal, it)) }
                Text(stringResource(safety?.let { it.pauseReason()?.labelRes() ?: R.string.benchmark_safety_ready } ?: R.string.benchmark_safety_unavailable))
                Text(stringResource(R.string.benchmark_foreground_note), style = MaterialTheme.typography.bodySmall)
                if (!notificationsEnabled) {
                    NotificationNotice()
                    if (!worker.active) TextButton(onClick = {
                        runCatching { context.startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                            .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)) }
                    }) { Text(stringResource(R.string.benchmark_enable_notifications)) }
                }
            }
        }
        if (!available && pinned != null) item { Text(stringResource(R.string.benchmark_unsupported)) }
        if (pinned != null && available) {
            item {
                SectionHeading(stringResource(R.string.benchmark_storage_models))
                prepared?.space?.let { space ->
                    Text(pluralStringResource(R.plurals.benchmark_storage_missing,
                        benchmarkByteQuantity(space.missingBytes), displaySize(space.missingBytes), space.missingBytes))
                    val retained = prepared.paths.keys.sumOf { pinned.models.getValue(it).sizeBytes }
                    Text(stringResource(R.string.benchmark_retained_models, displaySize(retained)))
                    Text(stringResource(R.string.benchmark_storage_required, displaySize(space.externalNeeded)))
                    Text(stringResource(R.string.benchmark_storage_available, displaySize(space.externalAvailable)))
                    Text(stringResource(R.string.benchmark_storage_internal, displaySize(BENCHMARK_RESULTS_SPACE)))
                    if (!space.enough) Text(stringResource(R.string.benchmark_storage_low))
                } ?: Text(stringResource(if (prepared?.inspectionFailed == true)
                    R.string.could_not_inspect_existing_android_downloads else R.string.benchmark_storage_checking))
                if (!worker.active) SecondaryAction(stringResource(R.string.benchmark_inspect_again), {
                    message = null
                    refresh++
                }, enabled = !busy && prepared?.batch == false && prepared.verifying == null)
            }
            items(pinned.models.entries.toList(), key = { it.key }) { (id, model) ->
                val state = prepared?.models?.get(id)
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(model.label, style = MaterialTheme.typography.titleSmall)
                        Text(displaySize(model.sizeBytes), style = MaterialTheme.typography.bodySmall)
                        when {
                            prepared?.verifying == id -> Text(stringResource(R.string.benchmark_model_verifying))
                            state?.path != null -> Text(stringResource(R.string.benchmark_model_ready))
                            state?.downloading == true -> {
                                Text(stringResource(R.string.benchmark_model_progress, displaySize(state.downloaded), displaySize(state.total)))
                                modelDownloadFraction(state.downloaded, state.total)?.let { fraction ->
                                    LinearProgressIndicator(progress = { fraction }, Modifier.fillMaxWidth())
                                }
                                state.message?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                            }
                            state?.message != null -> Text(checkNotNull(state.message), style = MaterialTheme.typography.bodySmall)
                            state != null -> Text(stringResource(R.string.benchmark_model_missing))
                        }
                        val qualification = preflight[id]
                        Text(stringResource(when (qualification) {
                            BenchmarkOutcome.COMPLETED -> R.string.benchmark_check_passed
                            BenchmarkOutcome.FAILED, BenchmarkOutcome.TIMEOUT, BenchmarkOutcome.BLOCKED -> R.string.benchmark_check_failed
                            BenchmarkOutcome.INTERRUPTED -> R.string.benchmark_check_cancelled
                            BenchmarkOutcome.RUNNING -> R.string.benchmark_model_verifying
                            null -> R.string.benchmark_check_missing
                        }), style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
            item {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    // Keep the model provider and applicable terms visible
                    // before the user's separate download decision.
                    Text(nativeString(R.string.benchmark_external_terms, "Hugging Face", "Gemma 2"),
                        style = MaterialTheme.typography.bodySmall)
                    TextButton(enabled = !worker.active, onClick = {
                        val terms = android.net.Uri.parse("https://gemma.ai/resources/terms/")
                        try {
                            context.startActivity(Intent(Intent.ACTION_VIEW, terms))
                        } catch (_: android.content.ActivityNotFoundException) {
                            android.widget.Toast.makeText(context, terms.toString(), android.widget.Toast.LENGTH_LONG).show()
                        }
                    }) { Text(nativeString(R.string.benchmark_view_terms, "Gemma 2")) }
                    if (!modelsReady) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(checked = allowMetered, onCheckedChange = { allowMetered = it }, enabled = prepared?.batch != true && !worker.active)
                            Text(stringResource(R.string.benchmark_metered))
                        }
                        if (prepared?.batch == true) {
                            SecondaryAction(stringResource(R.string.benchmark_cancel_download), { preparation?.cancel() })
                        } else {
                            PrimaryAction(stringResource(R.string.benchmark_download), { preparation?.downloadMissing(allowMetered) },
                                enabled = prepared?.checked == true && prepared.space?.enough == true && prepared.verifying == null && !worker.active)
                        }
                        if (prepared?.transferFailed == true && !prepared.inspectionFailed)
                            Text(stringResource(R.string.benchmark_model_error))
                        Text(stringResource(R.string.benchmark_download_note), style = MaterialTheme.typography.bodySmall)
                    }
                    if (prepared?.paths?.isNotEmpty() == true) {
                        SecondaryAction(stringResource(R.string.benchmark_cleanup_models), {
                            busy = true
                            scope.launch {
                                try { cleanupPreview = preparation?.cleanup() }
                                catch (_: Exception) { message = R.string.benchmark_cleanup_error }
                                finally { busy = false }
                            }
                        }, enabled = !worker.active && !nativeBusy && !busy && !prepared.batch, destructive = true)
                    }
                    cleanupResult?.let { result ->
                        val removed = result.removedConfigIds
                        if (removed.isNotEmpty()) Text(pluralStringResource(R.plurals.benchmark_cleanup_removed, removed.size, removed.size,
                            displaySize(removed.sumOf { pinned.models.getValue(it).sizeBytes })))
                        if (result.reason != SummaryBenchmarkCleanupReason.AVAILABLE || result.retainedConfigIds.isNotEmpty()) {
                            Text(stringResource(result.cleanupReasonRes()))
                        }
                    }
                    SecondaryAction(stringResource(R.string.benchmark_check_models), { start(true) }, enabled = canStart)
                    Text(stringResource(R.string.benchmark_check_note), style = MaterialTheme.typography.bodySmall)
                    SectionHeading(stringResource(R.string.benchmark_deadline_heading))
                    Column(Modifier.selectableGroup()) {
                        val chosen = selected?.deadlineMs ?: deadline
                        BENCHMARK_DEADLINES_MS.sorted().forEach { option ->
                            val changeable = selected == null && !worker.active
                            Row(Modifier.fillMaxWidth().selectable(chosen == option, enabled = changeable,
                                role = Role.RadioButton, onClick = { deadline = option }).padding(vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically) {
                                RadioButton(selected = chosen == option, onClick = null, enabled = changeable)
                                val seconds = (option / 1000).toInt()
                                Text(pluralStringResource(R.plurals.benchmark_deadline_seconds, seconds, seconds), Modifier.padding(start = 8.dp))
                            }
                        }
                        val hours = (chosen * BENCHMARK_WORKLOAD_SIZE / 3_600_000L).toInt()
                        Text(pluralStringResource(R.plurals.benchmark_time_budget, hours, hours))
                    }
                    Text(stringResource(R.string.benchmark_profile_settings), style = MaterialTheme.typography.bodySmall)
                    Text(stringResource(R.string.benchmark_deadline_note), style = MaterialTheme.typography.bodySmall)
                    if (selected?.attemptLimitReached == true) Text(stringResource(R.string.benchmark_attempt_limit))
                    if (!worker.active && nativeBusy) Text(stringResource(R.string.benchmark_worker_busy))
                    if (selected?.complete == true || selected?.attemptLimitReached == true || !currentBuildMatches) {
                        SecondaryAction(stringResource(R.string.benchmark_new_campaign), {
                            selectedId = null; creatingNew = true
                        }, enabled = !worker.active && !saved.full && saved.unsaved.isEmpty() && !saved.inventoryFailed)
                    } else {
                        PrimaryAction(stringResource(if (selected == null) R.string.benchmark_start else R.string.benchmark_resume),
                            { start(false) }, enabled = canStart && (selected != null || !saved.full), icon = R.drawable.ic_play)
                    }
                }
            }
        }
        if (selected != null && selected.attempts.isNotEmpty()) {
            item { SectionHeading(stringResource(R.string.benchmark_attempts)) }
            items(selected.attempts.asReversed(), key = { "${selected.id}:${it.cell.number}:${it.attemptNumber}" }) { attempt ->
                BenchmarkAttemptRow(attempt) {
                    scope.launch {
                        reply = withContext(Dispatchers.IO) { runCatching { storage.readReply(selected.id, attempt) }.getOrNull() }
                        if (reply == null) message = R.string.benchmark_reply_unavailable
                    }
                }
            }
        }
        item { Column(Modifier.padding(bottom = 12.dp)) {} }
    }
}

@Composable
internal fun campaignLabel(campaign: SummaryBenchmarkCampaign): String = nativeString(
    R.string.benchmark_campaign_label, (campaign.deadlineMs / 1000).toInt(), campaign.finishedCells, campaign.id.take(8),
)

@Composable
private fun BenchmarkAttemptRow(attempt: BenchmarkAttempt, onReply: () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            val cell = attempt.cell
            Text(nativeString(R.string.benchmark_attempt_entry, cell.number, cell.configId, cell.taskId, attempt.attemptNumber),
                style = MaterialTheme.typography.titleSmall)
            Text(stringResource(attempt.outcome.labelRes()))
            if (attempt.outcome == BenchmarkOutcome.FAILED) Text(stringResource(R.string.benchmark_model_failed))
            attempt.measurements.elapsedMs?.let { Text(stringResource(R.string.benchmark_elapsed, it)) }
            attempt.measurements.outputTokens?.let { Text(stringResource(R.string.benchmark_output_tokens, it)) }
            if (attempt.outcome != BenchmarkOutcome.RUNNING && attempt.measurements.outputTokens != null) {
                TextButton(onClick = onReply) { Text(stringResource(R.string.benchmark_local_reply)) }
            }
        }
    }
}

private fun BenchmarkOutcome.labelRes(): Int = when (this) {
    BenchmarkOutcome.COMPLETED -> R.string.benchmark_outcome_completed
    BenchmarkOutcome.TIMEOUT -> R.string.benchmark_outcome_timeout
    BenchmarkOutcome.FAILED -> R.string.benchmark_outcome_failed
    BenchmarkOutcome.BLOCKED -> R.string.benchmark_outcome_blocked
    BenchmarkOutcome.INTERRUPTED -> R.string.benchmark_outcome_interrupted
    BenchmarkOutcome.RUNNING -> R.string.benchmark_outcome_running
}

private fun BenchmarkPause.labelRes(): Int = when (this) {
    BenchmarkPause.USER -> R.string.benchmark_requested_pause
    BenchmarkPause.UNAVAILABLE -> R.string.benchmark_safety_unavailable
    BenchmarkPause.POWER -> R.string.benchmark_safety_power
    BenchmarkPause.RESERVE -> R.string.benchmark_safety_reserve
    BenchmarkPause.HEAT -> R.string.benchmark_safety_heat
    BenchmarkPause.MEMORY -> R.string.benchmark_safety_memory
    BenchmarkPause.SERVICE_TIMEOUT -> R.string.benchmark_service_timeout
    BenchmarkPause.RECOVERED -> R.string.benchmark_recovered_pause
    BenchmarkPause.MODEL_BLOCKED -> R.string.benchmark_model_blocked
    BenchmarkPause.ATTEMPT_LIMIT -> R.string.benchmark_attempt_limit
    BenchmarkPause.STORAGE -> R.string.benchmark_storage_error
    BenchmarkPause.WORKER_BUSY -> R.string.benchmark_worker_busy
    BenchmarkPause.START_ERROR -> R.string.benchmark_start_error
    BenchmarkPause.WORKER_ERROR -> R.string.benchmark_worker_error
}

private fun SummaryBenchmarkCleanup.cleanupReasonRes(): Int = when (reason) {
    SummaryBenchmarkCleanupReason.AVAILABLE, SummaryBenchmarkCleanupReason.REFERENCED -> R.string.benchmark_cleanup_referenced
    SummaryBenchmarkCleanupReason.NO_OWNED_FILES -> R.string.benchmark_cleanup_none
    SummaryBenchmarkCleanupReason.REFERENCE_INVENTORY_UNAVAILABLE -> R.string.benchmark_cleanup_unavailable
    SummaryBenchmarkCleanupReason.BUSY -> R.string.benchmark_worker_busy
    SummaryBenchmarkCleanupReason.STORAGE_ERROR -> R.string.benchmark_cleanup_error
}
