package com.trollm.app.ui

import android.content.Context
import android.content.Intent
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.trollm.app.BuildConfig
import com.trollm.app.FrozenReplayLaunch
import com.trollm.app.FrozenReplayLaunchState
import com.trollm.app.FrozenReplaySaved
import com.trollm.app.FrozenReplayState
import com.trollm.app.FrozenReplayViewModel
import com.trollm.app.RunObservationBackoff
import com.trollm.app.StatusTone
import kotlinx.coroutines.delay

private object OpenLocalReplayPack : ActivityResultContracts.OpenDocument() {
    override fun createIntent(context: Context, input: Array<String>): Intent =
        super.createIntent(context, input).putExtra(Intent.EXTRA_LOCAL_ONLY, true)
}

@Composable
internal fun FrozenReplayScreen(viewModel: FrozenReplayViewModel, onBack: () -> Unit) {
    val state by viewModel.ui.collectAsStateWithLifecycle()
    val launchState by FrozenReplayLaunch.state.collectAsStateWithLifecycle()
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val (notificationsEnabled, prepareNotifications) = rememberRunNotifications()
    var deleteTarget by remember { mutableStateOf<FrozenReplaySaved?>(null) }
    val open = rememberLauncherForActivityResult(OpenLocalReplayPack) { uri ->
        uri?.let(viewModel::importPack)
    }
    val save = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/json") }, viewModel::save)
    var pendingTrace by rememberSaveable { mutableStateOf<String?>(null) }
    val saveTrace = rememberLauncherForActivityResult(
        remember { CreateLocalEvidenceDocument("application/octet-stream") },
    ) { uri ->
        val id = pendingTrace
        pendingTrace = null
        if (id != null && uri != null) viewModel.savePerfetto(id, uri)
    }

    LaunchedEffect(viewModel, lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            val backoff = RunObservationBackoff()
            var success = viewModel.refresh()
            while (true) {
                delay(backoff.afterRead(success))
                success = viewModel.refresh(discover = false)
            }
        }
    }
    LaunchedEffect(launchState) {
        if (launchState !is FrozenReplayLaunchState.Idle && launchState !is FrozenReplayLaunchState.Pending) {
            viewModel.refresh()
        }
    }

    val report = state.export
    var reportPage by remember(report) { mutableStateOf(0) }
    val scroll = rememberScrollState()
    LaunchedEffect(report, reportPage) {
        if (report != null) scroll.scrollTo(0)
    }
    val back = if (report == null) onBack else viewModel::closeReview
    BackHandler(report != null, onBack = back)
    Column(
        Modifier.fillMaxSize().verticalScroll(scroll).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        if (report != null) {
            ScreenHeader("Rerun report", onBack = back)
            if (report.capturedSource) Text("From one saved prompt. No score was assigned.")
            Text(if (report.includeContent) "Measurements and new replies" else "Measurements only")
            Text("${report.byteCount} bytes · ${report.hardwareSampleCount} hardware samples")
            if (report.includesFirmwareBuild) Text("This report includes the device’s firmware build identifier.")
            if (report.includeContent) Text("New replies may contain private information.")
            state.message?.let { Text(it, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
            PrimaryAction(
                if (report.includeContent) "Save with replies" else "Save measurements",
                enabled = !state.busy && !state.exportPending,
                onClick = { viewModel.prepareSave()?.let(save::launch) },
            )
            if (report.pageCount > 1) {
                Text("Page ${reportPage + 1} of ${report.pageCount}")
                Row {
                    TextButton(onClick = { reportPage-- }, enabled = reportPage > 0) { Text("Previous page") }
                    TextButton(onClick = { reportPage++ }, enabled = reportPage + 1 < report.pageCount) { Text("Next page") }
                }
            }
            SelectionContainer {
                Text(report.page(reportPage), fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
            }
            return@Column
        }

        val settingUpRerun = state.selection != null || state.capturedEventSeq != null
        ScreenHeader(
            when {
                state.capturedEventSeq != null -> "Run this prompt again?"
                state.selection != null -> "Run prompts from a file"
                else -> "Prompt reruns"
            },
            onBack = onBack,
        )
        if (settingUpRerun) {
            ContentCard {
                val pending = launchState is FrozenReplayLaunchState.Pending || FrozenReplayLaunch.startInFlight
                state.selection?.let { selection ->
                    SectionHeading(selection.label)
                    Text(selection.model.engine.displayName)
                    Text("Choose a file of saved prompts to run on this device. Tool actions stay off.")
                    SecondaryAction(
                        "Choose file",
                        enabled = !state.busy && !pending,
                        onClick = {
                            viewModel.clearPack()
                            open.launch(arrayOf("*/*"))
                        },
                    )
                }
                if (state.capturedEventSeq != null) {
                    Text("Uses the saved prompt, model and settings to generate a new answer. Tool actions stay off.")
                    if (state.busy && state.draft == null) Text("Checking the saved prompt and model…")
                }
                state.draft?.let { draft ->
                    val preview = draft.preview
                    if (state.capturedEventSeq == null) {
                        Text(if (preview.caseCount == 1) "1 saved prompt" else "${preview.caseCount} saved prompts")
                    }
                    var showDetails by remember(preview.packSha256) { mutableStateOf(false) }
                    TextButton(onClick = { showDetails = !showDetails }) {
                        Text(if (showDetails) "Hide technical details" else "Show technical details")
                    }
                    if (showDetails) {
                        Text("Context ${preview.contextTokens} tokens · Temperature ${preview.temperature} · Top-p ${preview.topP} · Seed ${preview.seed}")
                        SelectionContainer {
                            Text(
                                "Run setup SHA-256\n${preview.packSha256}\nModel SHA-256\n${preview.modelSha256}",
                                fontFamily = FontFamily.Monospace,
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                    SectionHeading("Save on this device")
                    Text(
                        "Measurements include a Perfetto trace of model phases and available device readings. Choose whether to keep the new replies too.",
                        style = MaterialTheme.typography.bodySmall,
                    )
                    if (BuildConfig.DIAGNOSTIC) Text(SYSTEM_TRACE_DISCLOSURE, style = MaterialTheme.typography.bodySmall)
                    Column(Modifier.selectableGroup(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        ReplayPrivacyChoice("Measurements only", !draft.includeContent) { viewModel.includeReplies(false) }
                        ReplayPrivacyChoice("Measurements and new replies", draft.includeContent) {
                            viewModel.includeReplies(true)
                        }
                    }
                    PrimaryAction(
                        when {
                            state.capturedEventSeq != null -> "Run again"
                            preview.caseCount == 1 -> "Run saved prompt"
                            else -> "Run saved prompts"
                        },
                        enabled = state.startAvailable && !pending,
                        onClick = { if (viewModel.start()) prepareNotifications() },
                    )
                }
            }
        }
        when (val phase = launchState) {
            is FrozenReplayLaunchState.Pending -> StatusPanel("Starting…", tone = StatusTone.INFO)
            FrozenReplayLaunchState.Unconfirmed -> StatusPanel(
                "Start could not be confirmed. Check Prompt reruns before trying again.", tone = StatusTone.WARNING,
            )
            is FrozenReplayLaunchState.Rejected -> StatusPanel(
                "The run did not start",
                phase.reason.nextStep,
                tone = StatusTone.WARNING,
            )
            else -> Unit
        }
        if (!notificationsEnabled && (launchState is FrozenReplayLaunchState.Pending ||
                state.saved.any { it.status?.workerActive == true })) {
            NotificationNotice()
        }
        state.message?.let { Text(it, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
        if (settingUpRerun) SectionHeading("Prompt reruns")
        when {
            state.readingHistory -> Text("Checking prompt reruns…")
            state.historyUnavailable -> StatusPanel("Prompt reruns are unavailable. Checking again…", tone = StatusTone.WARNING)
            state.saved.isEmpty() -> Text(
                if (!settingUpRerun) "No reruns yet. Open a saved prompt in History or choose a model in Setup to run prompts from a file."
                else "No reruns yet.",
            )
        }
        state.saved.forEach { entry ->
            val status = entry.status
            ContentCard {
                SectionHeading(status?.state?.label ?: "Status unknown")
                if (entry.stale) Text("Last known status. Checking again…")
                Text(entry.id, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                status?.let {
                    if (it.capturedSource) Text("From one saved prompt")
                    Text(
                        when {
                            it.planned > 1 -> "${it.completed} of ${it.planned} results recorded"
                            it.completed == 1 -> "Result available"
                            it.workerActive -> "Prompt pending"
                            else -> "No result recorded"
                        },
                    )
                    if (it.state == FrozenReplayState.INTERRUPTED) Text("The run was interrupted.")
                    if (it.canCancel) SecondaryAction(
                        "Cancel run", enabled = !state.busy, destructive = true,
                        onClick = { viewModel.cancel(entry.id) },
                    )
                    if (it.canInspect) {
                        it.perfetto?.let(::traceCoverageMessage)?.let { warning -> Text(warning) }
                        if (it.canExportTrace) TimelineButton(entry.id, !state.busy && !entry.stale && pendingTrace == null) {
                            viewModel.timelineSummary(entry.id)
                        }
                        if (it.canExportTrace) PerfettoViewerButton(entry.id, !state.busy && !entry.stale && pendingTrace == null,
                            it.perfetto?.let(::traceCoverageMessage)) { viewModel.openPerfetto(entry.id) }
                        if (it.canExportTrace) SecondaryAction(
                            "Save Perfetto trace…", enabled = !state.busy && !entry.stale && pendingTrace == null,
                            onClick = {
                                pendingTrace = entry.id
                                saveTrace.launch("trollm-rerun-${entry.id}.pftrace")
                            },
                        )
                        SecondaryAction("Review measurements", enabled = !state.busy,
                            onClick = { viewModel.review(entry.id, includeContent = false) })
                        if (it.contentCaptured) SecondaryAction("Review with replies", enabled = !state.busy,
                            onClick = { viewModel.review(entry.id, includeContent = true) })
                    }
                }
                if (status == null || status.canInspect) SecondaryAction(
                    "Delete rerun", enabled = !state.busy, destructive = true,
                    onClick = { deleteTarget = entry },
                )
            }
        }
    }
    deleteTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { deleteTarget = null },
            title = { Text("Delete this rerun?") },
            text = { Text("This removes the saved measurements and any new replies from this device.") },
            confirmButton = {
                TextButton(onClick = {
                    deleteTarget = null
                    viewModel.delete(target.id)
                }) { Text("Delete") }
            },
            dismissButton = { TextButton(onClick = { deleteTarget = null }) { Text("Keep rerun") } },
        )
    }
}

@Composable
private fun ReplayPrivacyChoice(label: String, selected: Boolean, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .selectable(selected, role = Role.RadioButton, onClick = onClick)
            .padding(vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RadioButton(selected, onClick = null)
        Text(label)
    }
}
