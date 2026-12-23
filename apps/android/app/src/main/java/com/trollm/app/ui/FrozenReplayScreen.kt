package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeQuantity
import com.trollm.app.nativeString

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
import androidx.compose.runtime.mutableIntStateOf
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
    val withModelWarning = rememberModelWarning()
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
            ScreenHeader(nativeString(R.string.rerun_report), onBack = back)
            if (report.capturedSource) Text(nativeString(R.string.from_one_saved_prompt_no_score_was))
            Text(if (report.includeContent) nativeString(R.string.measurements_and_new_replies) else nativeString(R.string.measurements_only))
            Text(nativeString(R.string.value_bytes_value_hardware_samples, report.byteCount, report.hardwareSampleCount))
            if (report.includesFirmwareBuild) Text(nativeString(R.string.this_report_includes_the_device_s_firmware))
            if (report.includeContent) Text(nativeString(R.string.new_replies_may_contain_private_information))
            if (report.replies.isNotEmpty()) {
                var selected by rememberSaveable(report.runId, report.includeContent) { mutableIntStateOf(0) }
                if (report.replies.size > 1) {
                    Text(nativeString(R.string.page_value_of_value, selected + 1, report.replies.size))
                    Row {
                        TextButton(onClick = { selected-- }, enabled = selected > 0) { Text(nativeString(R.string.previous_page)) }
                        TextButton(onClick = { selected++ }, enabled = selected < report.replies.lastIndex) { Text(nativeString(R.string.next_page)) }
                    }
                }
                ReportAnswerAction(report.replies[selected])
            }
            state.message?.let { Text(it.text(), modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
            PrimaryAction(
                if (report.includeContent) nativeString(R.string.save_with_replies) else nativeString(R.string.save_measurements),
                enabled = !state.busy && !state.exportPending,
                onClick = { viewModel.prepareSave()?.let(save::launch) },
            )
            if (report.pageCount > 1) {
                Text(nativeString(R.string.page_value_of_value, reportPage + 1, report.pageCount))
                Row {
                    TextButton(onClick = { reportPage-- }, enabled = reportPage > 0) { Text(nativeString(R.string.previous_page)) }
                    TextButton(onClick = { reportPage++ }, enabled = reportPage + 1 < report.pageCount) { Text(nativeString(R.string.next_page)) }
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
                state.capturedEventSeq != null -> nativeString(R.string.run_this_prompt_again)
                state.selection != null -> nativeString(R.string.run_prompts_from_a_file_f0e45)
                else -> nativeString(R.string.prompt_reruns)
            },
            onBack = onBack,
        )
        if (settingUpRerun) {
            ContentCard {
                val pending = launchState is FrozenReplayLaunchState.Pending || FrozenReplayLaunch.startInFlight
                state.selection?.let { selection ->
                    SectionHeading(selection.displayLabel)
                    Text(selection.model.engine.displayName)
                    Text(nativeString(R.string.choose_a_file_of_saved_prompts_to))
                    SecondaryAction(
                        nativeString(R.string.choose_file),
                        enabled = !state.busy && !pending,
                        onClick = {
                            viewModel.clearPack()
                            open.launch(arrayOf("*/*"))
                        },
                    )
                }
                if (state.capturedEventSeq != null) {
                    Text(nativeString(R.string.uses_the_saved_prompt_model_and_settings))
                    if (state.busy && state.draft == null) Text(nativeString(R.string.checking_the_saved_prompt_and_model))
                }
                state.draft?.let { draft ->
                    val preview = draft.preview
                    if (state.capturedEventSeq == null) {
                        Text(nativeQuantity(R.plurals.saved_prompts_count, preview.caseCount, "%1\$d saved prompt", "%1\$d saved prompts"))
                    }
                    var showDetails by rememberSaveable(preview.packSha256) { mutableStateOf(false) }
                    TextButton(onClick = { showDetails = !showDetails }) {
                        Text(if (showDetails) nativeString(R.string.hide_technical_details) else nativeString(R.string.show_technical_details))
                    }
                    if (showDetails) {
                        Text(nativeString(R.string.context_value_tokens_temperature_value_top_p, preview.contextTokens, preview.temperature, preview.topP, preview.seed))
                        SelectionContainer {
                            Text(
                                nativeString(R.string.run_setup_sha_256_value_model_sha, preview.packSha256, preview.modelSha256),
                                fontFamily = FontFamily.Monospace,
                                style = MaterialTheme.typography.bodySmall,
                            )
                        }
                    }
                    SectionHeading(nativeString(R.string.save_on_this_device))
                    Text(
                        nativeString(R.string.measurements_include_a_perfetto_trace_of_model),
                        style = MaterialTheme.typography.bodySmall,
                    )
                    if (BuildConfig.DIAGNOSTIC) Text(SYSTEM_TRACE_DISCLOSURE, style = MaterialTheme.typography.bodySmall)
                    Column(Modifier.selectableGroup(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        ReplayPrivacyChoice(nativeString(R.string.measurements_only), !draft.includeContent) { viewModel.includeReplies(false) }
                        ReplayPrivacyChoice(nativeString(R.string.measurements_and_new_replies), draft.includeContent) {
                            viewModel.includeReplies(true)
                        }
                    }
                    PrimaryAction(
                        when {
                            state.capturedEventSeq != null -> nativeString(R.string.run_again)
                            preview.caseCount == 1 -> nativeString(R.string.run_saved_prompt)
                            else -> nativeString(R.string.run_saved_prompts)
                        },
                        enabled = state.startAvailable && !pending,
                        onClick = { withModelWarning { if (viewModel.start()) prepareNotifications() } },
                    )
                }
            }
        }
        when (val phase = launchState) {
            is FrozenReplayLaunchState.Pending -> StatusPanel(nativeString(R.string.starting), tone = StatusTone.INFO)
            FrozenReplayLaunchState.Unconfirmed -> StatusPanel(
                nativeString(R.string.start_could_not_be_confirmed_check_prompt), tone = StatusTone.WARNING,
            )
            is FrozenReplayLaunchState.Rejected -> StatusPanel(
                nativeString(R.string.the_run_did_not_start),
                phase.reason.nextStep,
                tone = StatusTone.WARNING,
            )
            else -> Unit
        }
        if (!notificationsEnabled && (launchState is FrozenReplayLaunchState.Pending ||
                state.saved.any { it.status?.workerActive == true })) {
            NotificationNotice()
        }
        state.message?.let { Text(it.text(), modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
        if (settingUpRerun) SectionHeading(nativeString(R.string.prompt_reruns))
        when {
            state.readingHistory -> Text(nativeString(R.string.checking_prompt_reruns))
            state.historyUnavailable -> StatusPanel(nativeString(R.string.prompt_reruns_are_unavailable_checking_again), tone = StatusTone.WARNING)
            state.saved.isEmpty() -> Text(
                if (!settingUpRerun) nativeString(R.string.no_reruns_yet_open_a_saved_prompt)
                else nativeString(R.string.no_reruns_yet),
            )
        }
        state.saved.forEach { entry ->
            val status = entry.status
            ContentCard {
                SectionHeading(status?.state?.label ?: nativeString(R.string.status_unknown))
                if (entry.stale) Text(nativeString(R.string.last_known_status_checking_again))
                Text(entry.id, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall)
                status?.let {
                    if (it.capturedSource) Text(nativeString(R.string.from_one_saved_prompt))
                    Text(
                        when {
                            it.planned > 1 -> nativeString(R.string.value_of_value_results_recorded, it.completed, it.planned)
                            it.completed == 1 -> nativeString(R.string.result_available)
                            it.workerActive -> nativeString(R.string.prompt_pending)
                            else -> nativeString(R.string.no_result_recorded)
                        },
                    )
                    if (it.state == FrozenReplayState.INTERRUPTED) Text(nativeString(R.string.the_run_was_interrupted))
                    if (it.canCancel) SecondaryAction(
                        nativeString(R.string.cancel_run), enabled = !state.busy, destructive = true,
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
                            nativeString(R.string.save_perfetto_trace), enabled = !state.busy && !entry.stale && pendingTrace == null,
                            onClick = {
                                pendingTrace = entry.id
                                saveTrace.launch("trollm-rerun-${entry.id}.pftrace")
                            },
                        )
                        SecondaryAction(nativeString(R.string.review_measurements), enabled = !state.busy,
                            onClick = { viewModel.review(entry.id, includeContent = false) })
                        if (it.contentCaptured) SecondaryAction(nativeString(R.string.review_with_replies), enabled = !state.busy,
                            onClick = { viewModel.review(entry.id, includeContent = true) })
                    }
                }
                if (status == null || status.canInspect) SecondaryAction(
                    nativeString(R.string.delete_rerun), enabled = !state.busy, destructive = true,
                    onClick = { deleteTarget = entry },
                )
            }
        }
    }
    deleteTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { deleteTarget = null },
            title = { Text(nativeString(R.string.delete_this_rerun)) },
            text = { Text(nativeString(R.string.this_removes_the_saved_measurements_and_any)) },
            confirmButton = {
                TextButton(onClick = {
                    deleteTarget = null
                    viewModel.delete(target.id)
                }) { Text(nativeString(R.string.delete)) }
            },
            dismissButton = { TextButton(onClick = { deleteTarget = null }) { Text(nativeString(R.string.keep_rerun)) } },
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
