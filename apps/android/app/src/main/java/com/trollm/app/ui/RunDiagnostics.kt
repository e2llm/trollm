package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

import android.content.Context
import android.content.Intent
import android.view.WindowManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogWindowProvider
import com.trollm.app.BuildConfig
import com.trollm.app.DiagnosticArchiveZip
import com.trollm.app.DeviceDiagnostics
import com.trollm.app.SavedModelCall
import com.trollm.app.catchingOperation
import com.trollm.app.savedModelCalls
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import uniffi.trollm_uniffi.DiagnosticBuildIdentity
import uniffi.trollm_uniffi.DiagnosticArchiveBudget
import uniffi.trollm_uniffi.DiagnosticLevel
import uniffi.trollm_uniffi.TrollmException
import uniffi.trollm_uniffi.TrollmRuntime

private fun DiagnosticLevel.label() = when (this) {
    DiagnosticLevel.OFF -> nativeString(R.string.off, english = "Off")
    DiagnosticLevel.RECEIPTS -> nativeString(R.string.measurements_only, english = "Measurements only")
    DiagnosticLevel.CONTENT -> nativeString(R.string.measurements_and_text, english = "Measurements and text")
}

private fun DiagnosticLevel.description() = when (this) {
    DiagnosticLevel.OFF -> nativeString(R.string.keep_the_answer_and_normal_run_history, english = "Keep the answer and normal run history.")
    DiagnosticLevel.RECEIPTS -> nativeString(R.string.save_a_perfetto_trace_with_step_timings, english = "Save a Perfetto trace with step timings, memory, temperature and battery readings.")
    DiagnosticLevel.CONTENT -> nativeString(R.string.save_the_trace_and_a_separate_record, english = "Save the trace and a separate record of prompts and replies, which may include inputs and tool results.")
}

private fun DiagnosticArchiveBudget.label() = when (this) {
    DiagnosticArchiveBudget.COMPACT -> nativeString(R.string.compact, english = "Compact")
    DiagnosticArchiveBudget.EXTENDED -> nativeString(R.string.extended, english = "Extended")
}

internal fun traceStorageDescription(budget: DiagnosticArchiveBudget, level: DiagnosticLevel): String {
    val content = level == DiagnosticLevel.CONTENT
    val (trace, archive) = when (budget) {
        DiagnosticArchiveBudget.COMPACT -> 12 to (if (content) 5 else 1)
        DiagnosticArchiveBudget.EXTENDED -> 96 to (if (content) 64 else 4)
    }
    return nativeString(R.string.up_to_value_mib_for_the_timeline, trace, archive, english = "Up to %1\$s MiB for the timeline and %2\$s MiB for the archive per worker.")
}

internal fun diagnosticCaptureCeiling(requested: String?): DiagnosticLevel = when (requested) {
    null, "content" -> DiagnosticLevel.CONTENT
    "receipts" -> DiagnosticLevel.RECEIPTS
    else -> DiagnosticLevel.OFF
}

internal fun resumeSetupReady(diagnosticBuild: Boolean, workerActive: Boolean, identityLoaded: Boolean): Boolean =
    !diagnosticBuild || workerActive || identityLoaded

internal val SYSTEM_TRACE_DISCLOSURE: String get() = nativeString(R.string.diagnostic_system_trace)

@Composable
internal fun DiagnosticConsent(
    level: DiagnosticLevel, budget: DiagnosticArchiveBudget, enabled: Boolean, ceiling: DiagnosticLevel?,
    onChange: (DiagnosticLevel) -> Unit, onBudgetChange: (DiagnosticArchiveBudget) -> Unit,
) {
    var showStorage by rememberSaveable { mutableStateOf(false) }
    val maximum = ceiling ?: DiagnosticLevel.OFF
    val effective = minOf(level, maximum)
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        DiagnosticSelector(
            title = nativeString(R.string.save_extra_run_details),
            controlLabel = nativeString(R.string.save_extra_run_details),
            currentValue = effective.label(),
            enabled = enabled && maximum != DiagnosticLevel.OFF,
            sectionHeading = true,
        ) { close ->
            DiagnosticLevel.entries.filter { it <= maximum }.forEach { choice ->
                DiagnosticChoice(choice.label(), effective == choice, enabled, choice.description()) {
                    onChange(choice)
                    close()
                }
            }
        }
        if (ceiling == null) {
            Text(nativeString(R.string.extra_details_are_off_until_the_flow))
        } else if (ceiling == DiagnosticLevel.OFF) {
            Text(nativeString(R.string.this_flow_keeps_extra_details_off))
        } else if (ceiling == DiagnosticLevel.RECEIPTS) {
            Text(nativeString(R.string.this_flow_can_save_measurements_only))
        }
        if (effective != DiagnosticLevel.OFF) {
            Text(nativeString(R.string.saved_in_this_app_export_the_perfetto),
                style = MaterialTheme.typography.bodySmall)
            DisclosureRow(nativeString(R.string.storage_options), showStorage) { showStorage = !showStorage }
            if (showStorage) DiagnosticSelector(
                title = nativeString(R.string.storage_limit),
                controlLabel = nativeString(R.string.storage_limit),
                currentValue = budget.label(),
                enabled = enabled,
            ) { close ->
                DiagnosticArchiveBudget.entries.forEach { choice ->
                    DiagnosticChoice(choice.label(), budget == choice, enabled, traceStorageDescription(choice, effective)) {
                        onBudgetChange(choice)
                        close()
                    }
                }
            }
            if (BuildConfig.DIAGNOSTIC) {
                Text(SYSTEM_TRACE_DISCLOSURE, style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}

@Composable
private fun DiagnosticSelector(
    title: String,
    controlLabel: String,
    currentValue: String,
    enabled: Boolean,
    sectionHeading: Boolean = false,
    choices: @Composable (close: () -> Unit) -> Unit,
) {
    var expanded by remember(enabled) { mutableStateOf(false) }
    val titleContent: @Composable (Modifier) -> Unit = { modifier ->
        Text(
            title, modifier.semantics { heading() },
            style = if (sectionHeading) MaterialTheme.typography.titleLarge else MaterialTheme.typography.titleMedium,
        )
    }
    val selector: @Composable (Modifier, Boolean) -> Unit = { modifier, fillLabel ->
        OutlinedButton(
            onClick = { expanded = !expanded },
            enabled = enabled,
            modifier = modifier.heightIn(min = 48.dp).semantics {
                contentDescription = "$controlLabel, $currentValue"
                if (enabled) stateDescription = if (expanded) nativeString(R.string.expanded) else nativeString(R.string.collapsed)
            },
            shape = MaterialTheme.shapes.medium,
            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
        ) {
            Text(currentValue, modifier = Modifier.weight(1f, fill = fillLabel).clearAndSetSemantics {})
            DisclosureChevron(expanded)
        }
    }
    Column(Modifier.fillMaxWidth()) {
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val inlineMinimum = (264 * maxOf(1f, LocalDensity.current.fontScale)).dp
            val selectorMaxWidth = maxWidth * 0.52f
            if (maxWidth >= inlineMinimum) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    titleContent(Modifier.weight(1f))
                    selector(Modifier.widthIn(min = 88.dp, max = selectorMaxWidth), false)
                }
            } else {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    titleContent(Modifier)
                    selector(Modifier.fillMaxWidth(), true)
                }
            }
        }
        if (expanded) {
            Column(Modifier.fillMaxWidth().selectableGroup()) { choices { expanded = false } }
        }
    }
}

@Composable
private fun DiagnosticChoice(
    label: String, selected: Boolean, enabled: Boolean, description: String? = null, onClick: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .selectable(selected = selected, enabled = enabled, role = Role.RadioButton, onClick = onClick)
            .padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        RadioButton(selected = selected, onClick = null, enabled = enabled)
        Column(Modifier.weight(1f)) {
            Text(
                label,
                style = MaterialTheme.typography.bodyMedium,
                color = if (enabled) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (description != null) Text(description, style = MaterialTheme.typography.bodySmall)
        }
    }
}

internal class CreateLocalEvidenceDocument(mimeType: String) : ActivityResultContracts.CreateDocument(mimeType) {
    override fun createIntent(context: Context, input: String): Intent =
        super.createIntent(context, input).putExtra(Intent.EXTRA_LOCAL_ONLY, true)
}

private data class ExportPreview(val json: String, val content: Boolean) {
    val bytes = json.toByteArray(Charsets.UTF_8)
    val report = JSONObject(json)
    val hasReviewedCases = report.has("casePackSha256") && !report.has("modelCheck")
}

private data class StoredExport(val origin: String, val digest: String, val content: Boolean, val reviewedCases: Boolean)

private enum class EvidenceDelivery(val wire: String, val reviewedContent: Boolean, @androidx.annotation.StringRes private val labelId: Int) {
    METRICS("mlflow", false, R.string.queue_mlflow_metrics_b304c),
    CONTENT("mlflow", true, R.string.queue_reviewed_mlflow_artifact),
    EVALUATION("evalhub", false, R.string.queue_a_new_evalhub_evaluation);

    val label: String get() = nativeString(labelId)
}

/** Only captured build and model identities are used for historical recordings. */
internal fun reproductionFields(report: JSONObject, build: DiagnosticBuildIdentity? = null): List<Pair<String, String>> {
    fun JSONObject.pin(name: String, length: Int = 64): String? = optString(name)
        .takeIf { it.length == length && it.all { ch -> ch in '0'..'9' || ch in 'a'..'f' } }
    val device = report.optJSONObject("device") ?: JSONObject()
    val models = report.optJSONArray("models") ?: JSONArray()
    val unknown = nativeString(R.string.unknown, english = "Unknown")
    return buildList {
        add(nativeString(R.string.app_apk_sha_256, english = "App APK SHA-256 · ") to (device.pin("apkSha256") ?: unknown))
        add(nativeString(R.string.source_revision_73b99, english = "Source revision · ") to (device.pin("revision", 40) ?: unknown))
        add(nativeString(R.string.app_version, english = "App version · ") to (build?.appVersion ?: unknown))
        add(nativeString(R.string.update_code, english = "Update code · ") to (build?.appVersionCode?.toString() ?: unknown))
        add(nativeString(R.string.editor_revision, english = "Editor revision · ") to (build?.editorRevision ?: unknown))
        add(nativeString(R.string.perfetto_viewer_revision, english = "Perfetto viewer revision · ") to (build?.perfettoRevision ?: unknown))
        add(nativeString(R.string.flow_installation, english = "Flow installation · ") to (report.pin("installationSha256") ?: unknown))
        add(nativeString(R.string.capture, english = "Capture · ") to when (report.optString("level")) {
            "content" -> nativeString(R.string.measurements_and_text, english = "Measurements and text")
            "receipts" -> nativeString(R.string.measurements_only, english = "Measurements only")
            "off" -> nativeString(R.string.off, english = "Off")
            else -> unknown
        })
        val modelLabel = nativeString(R.string.model_sha_256_10ef9, english = "Model SHA-256 · ")
        if (models.length() == 0) add(modelLabel to unknown)
        for (i in 0 until models.length()) {
            add(modelLabel to (models.optJSONObject(i)?.pin("modelSha256") ?: unknown))
        }
    }
}

@Composable
internal fun RunDiagnosticPanel(
    runtime: TrollmRuntime, runId: String, active: Boolean, lastSeq: ULong?, modelCheckRun: Boolean,
    onCapturedReplay: (ULong) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var receipts by remember(runId) { mutableStateOf<String?>(null) }
    var buildIdentity by remember(runId) { mutableStateOf<DiagnosticBuildIdentity?>(null) }
    var exportLevel by remember(runId) { mutableStateOf<DiagnosticLevel?>(null) }
    var preview by remember(runId) { mutableStateOf<ExportPreview?>(null) }
    var capturedCalls by remember(runId) { mutableStateOf<List<SavedModelCall>?>(null) }
    var selectedCall by remember(runId) { mutableStateOf<SavedModelCall?>(null) }
    var storageExport by remember(runId) { mutableStateOf<ExportPreview?>(null) }
    var message by remember(runId) { mutableStateOf<NativeMessage?>(null) }
    var confirmSend by remember(runId) { mutableStateOf<ExportPreview?>(null) }
    var stored by remember(runId) { mutableStateOf<StoredExport?>(null) }
    var delivery by remember(runId) { mutableStateOf<EvidenceDelivery?>(null) }
    var activeCapture by remember(runId) { mutableStateOf(false) }
    var checkpointFailed by remember(runId) { mutableStateOf(false) }
    var checkpointRead by remember(runId) { mutableStateOf(false) }
    var receiver by remember { mutableStateOf(DeviceDiagnostics.receiver(context)) }
    var editReceiver by remember { mutableStateOf(false) }
    var moreOptions by rememberSaveable(runId) { mutableStateOf(false) }
    var reproduction by rememberSaveable(runId) { mutableStateOf(false) }
    var confirmDelete by remember(runId) { mutableStateOf(false) }
    var busy by remember(runId) { mutableStateOf(false) }
    var refresh by remember(runId) { mutableStateOf(0) }

    LaunchedEffect(runId, active, lastSeq, refresh, modelCheckRun) {
        catchingOperation {
            withContext(Dispatchers.IO) {
                Triple(runtime.activeDiagnosticWorker(runId) != null, runtime.readRunDiagnosticOverview(runId),
                    runtime.diagnosticCheckpointFailed(runId))
            }
        }.onSuccess { (working, overview, failed) ->
            activeCapture = working
            receipts = overview?.receiptsJson
            buildIdentity = overview?.buildIdentity
            checkpointFailed = failed
        }.onFailure {
            if (modelCheckRun) {
                receipts = null
                buildIdentity = null
                activeCapture = false
            }
            message = nativeMessage(R.string.saved_run_data_could_not_be_read)
        }
        checkpointRead = true
    }
    val save = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/json") }) { uri ->
        val selected = storageExport
        storageExport = null
        if (uri != null && selected != null) {
            scope.launch {
                message = catchingOperation {
                    withContext(Dispatchers.IO) {
                        checkNotNull(context.contentResolver.openOutputStream(uri, "w")).use { it.write(selected.bytes) }
                    }
                }.fold({ nativeMessage(R.string.export_saved) }, { nativeMessage(R.string.export_could_not_be_saved) })
            }
        }
    }
    val report = remember(receipts) { receipts?.let { JSONObject(it) } }
    HardwareTimelineExport(runtime, runId, active.takeIf { lastSeq != null }, refresh)
    val hasText = report?.optString("level") == "content"
    val modelCheck = report?.optJSONObject("modelCheck")
        ?.takeIf { it.optString("format") == "trollm.android-model-check.v1" }
    val hasDataSection = report != null || activeCapture || checkpointFailed || message != null || modelCheckRun
    if (hasDataSection) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            SectionHeading(nativeString(R.string.saved_run_data))
            if (activeCapture) Text(nativeString(R.string.extra_details_will_be_available_here_when))
            if (checkpointFailed) Text(nativeString(R.string.the_latest_run_data_could_not_be))
            if (modelCheckRun && modelCheck == null) {
                SectionHeading(nativeString(R.string.model_check))
                Text(when {
                    !checkpointRead -> nativeString(R.string.checking_for_saved_results)
                    activeCapture -> nativeString(R.string.a_model_check_is_in_progress)
                    else -> nativeString(R.string.no_measurements_were_saved_for_this_model)
                })
            }
            if (report != null) {
                if (active) Text(nativeString(R.string.showing_extra_details_saved_earlier_in_the))
                if (modelCheck != null) {
                    ModelCheckResults(report, modelCheck)
                }
                Text(if (hasText) DiagnosticLevel.CONTENT.label() else DiagnosticLevel.RECEIPTS.label())
                if (hasText) {
                    SecondaryAction(nativeString(R.string.view_prompts_and_replies), enabled = !active && !busy, onClick = {
                        busy = true
                        message = null
                        scope.launch {
                            catchingOperation {
                                withContext(Dispatchers.IO) {
                                    runtime.readRunDiagnostic(runId, true)?.let { savedModelCalls(JSONObject(it)) }.orEmpty()
                                }
                            }.onSuccess { capturedCalls = it }
                                .onFailure { message = nativeMessage(R.string.saved_prompts_and_replies_could_not_be) }
                            busy = false
                        }
                    })
                }
                SecondaryAction(nativeString(R.string.export_run_data), enabled = !busy, onClick = {
                    message = null
                    exportLevel = DiagnosticLevel.RECEIPTS
                })
                HardwareObservationPanel(report)
                DisclosureRow(nativeString(R.string.reproduction_details), reproduction) { reproduction = !reproduction }
                if (reproduction) SelectionContainer {
                    Column {
                        reproductionFields(report, buildIdentity).forEach { (label, value) ->
                            TechnicalField(label.trimEnd().trimEnd('·').trimEnd(), value, TextDirection.Content)
                        }
                    }
                }
                DisclosureRow(nativeString(R.string.more_saved_data_options), moreOptions) { moreOptions = !moreOptions }
                if (moreOptions) {
                    SecondaryAction(nativeString(R.string.set_up_a_destination), enabled = !busy, onClick = { editReceiver = true })
                    SecondaryAction(nativeString(R.string.delete_saved_run_data), enabled = !active && !busy, destructive = true,
                        onClick = { confirmDelete = true })
                }
            }
            if (moreOptions && stored?.origin == receiver) {
                val saved = checkNotNull(stored)
                Text(nativeString(R.string.the_destination_has_a_copy_of_this))
                EvidenceDelivery.entries.filter {
                    it != EvidenceDelivery.CONTENT || saved.content
                }.filter {
                    it != EvidenceDelivery.EVALUATION || saved.reviewedCases
                }.forEach { destination ->
                    SecondaryAction(destination.label, enabled = !busy, onClick = { delivery = destination })
                }
            }
            message?.let { Text(it.text()) }
        }
    }
    DiagnosticArchivePanel(
        runtime, runId, active, lastSeq, refresh, report != null, activeCapture, !hasDataSection,
    ) { refresh++ }

    exportLevel?.let { selectedLevel ->
        val canIncludeText = hasText && !active
        AlertDialog(
            onDismissRequest = { exportLevel = null },
            title = { Text(nativeString(R.string.export_run_data_c50d8)) },
            text = {
                Column(Modifier.selectableGroup()) {
                    DiagnosticChoice(
                        DiagnosticLevel.RECEIPTS.label(), selectedLevel == DiagnosticLevel.RECEIPTS, true,
                        nativeString(R.string.export_timings_device_information_and_available_readings),
                    ) { exportLevel = DiagnosticLevel.RECEIPTS }
                    if (hasText) DiagnosticChoice(
                        DiagnosticLevel.CONTENT.label(), selectedLevel == DiagnosticLevel.CONTENT, canIncludeText,
                        if (active) nativeString(R.string.available_after_the_run_pauses_or_ends)
                        else nativeString(R.string.also_include_saved_prompts_replies_and_tool),
                    ) { exportLevel = DiagnosticLevel.CONTENT }
                }
            },
            confirmButton = {
                val includeText = selectedLevel == DiagnosticLevel.CONTENT
                TextButton(enabled = !busy && (!includeText || canIncludeText), onClick = {
                    exportLevel = null
                    if (includeText) {
                        busy = true
                        scope.launch {
                            catchingOperation {
                                withContext(Dispatchers.IO) { runtime.readRunDiagnostic(runId, true) }
                            }.onSuccess { text ->
                                if (text == null) message = nativeMessage(R.string.no_saved_text_is_available)
                                else preview = ExportPreview(text, true)
                            }.onFailure { message = nativeMessage(R.string.saved_text_could_not_be_read) }
                            busy = false
                        }
                    } else {
                        receipts?.let { preview = ExportPreview(it, false) }
                    }
                }) { Text(nativeString(R.string.preview_export)) }
            },
            dismissButton = { TextButton(onClick = { exportLevel = null }) { Text(nativeString(R.string.cancel)) } },
        )
    }

    val call = selectedCall
    val calls = capturedCalls
    if (call != null) {
        AlertDialog(
            onDismissRequest = { selectedCall = null },
            title = { Text(nativeString(R.string.prompt_value, calls.orEmpty().indexOf(call) + 1)) },
            text = {
                SecureDiagnosticDialog()
                var showSettings by rememberSaveable(call.eventSeq.toString()) { mutableStateOf(false) }
                val promptText = (call.request.opt("prompt") as? String) ?: nativeString(R.string.saved_prompt_unavailable)
                val prompt = remember(promptText) { promptText.chunked(512) }
                val replyText = call.response ?: nativeString(R.string.original_answer_unavailable)
                val reply = remember(replyText) { replyText.chunked(512) }
                LazyColumn(Modifier.heightIn(max = 360.dp)) {
                    item { Text(nativeString(R.string.saved_prompt), style = MaterialTheme.typography.titleSmall) }
                    items(prompt) { line ->
                        SelectionContainer { Text(line, style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Content)) }
                    }
                    item { Text(nativeString(R.string.original_answer), style = MaterialTheme.typography.titleSmall) }
                    items(reply) { line ->
                        SelectionContainer { Text(line, style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Content)) }
                    }
                    item { DisclosureRow(nativeString(R.string.call_settings), showSettings) { showSettings = !showSettings } }
                    if (showSettings) {
                        item { Text(nativeString(R.string.event_number_value, call.eventSeq)) }
                        val settings = JSONObject(call.request.toString()).apply { remove("prompt") }.toString(2)
                        items(settings.lineSequence().flatMap { it.chunked(512) }.toList()) { line ->
                            SelectionContainer { Text(line, style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr)) }
                        }
                    }
                    if (!call.canRequestReplay) item { Text(nativeString(R.string.this_saved_prompt_can_t_be_run)) }
                }
            },
            confirmButton = {
                if (call.canRequestReplay) TextButton(enabled = !active, onClick = {
                    selectedCall = null
                    capturedCalls = null
                    onCapturedReplay(call.eventSeq)
                }) { Text(nativeString(R.string.run_this_prompt_again_5a9f7)) }
            },
            dismissButton = { TextButton(onClick = { selectedCall = null }) { Text(nativeString(R.string.back)) } },
        )
    } else if (calls != null) {
        AlertDialog(
            onDismissRequest = { capturedCalls = null },
            title = { Text(nativeString(R.string.saved_prompts_and_replies)) },
            text = {
                SecureDiagnosticDialog()
                LazyColumn(Modifier.heightIn(max = 360.dp)) {
                    if (calls.isEmpty()) item { Text(nativeString(R.string.no_prompts_were_saved)) }
                    itemsIndexed(calls) { index, saved ->
                        SecondaryAction(nativeString(R.string.prompt_value, index + 1), onClick = { selectedCall = saved })
                    }
                }
            },
            confirmButton = { TextButton(onClick = { capturedCalls = null }) { Text(nativeString(R.string.close)) } },
        )
    }

    preview?.let { export ->
        AlertDialog(
            onDismissRequest = { preview = null },
            title = { Text(nativeString(R.string.preview_run_data)) },
            text = {
                if (export.content) SecureDiagnosticDialog()
                var showFile by rememberSaveable(export.content) { mutableStateOf(export.content) }
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    val level = if (export.content) DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                    Text(level.label(), style = MaterialTheme.typography.titleSmall)
                    Text(if (export.content) nativeString(R.string.review_the_text_for_private_information_before)
                         else nativeString(R.string.includes_timings_model_and_device_information_and))
                    Text(nativeString(R.string.json_file_value_bytes, export.bytes.size))
                    DisclosureRow(nativeString(R.string.file_contents), showFile) { showFile = !showFile }
                    if (showFile) {
                        val lines = remember(export) {
                            export.report.toString(2).lineSequence().flatMap { it.chunked(512) }.toList()
                        }
                        LazyColumn(Modifier.heightIn(max = 240.dp)) {
                            items(lines) { line -> Text(line, style = MaterialTheme.typography.bodySmall) }
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    storageExport = export
                    preview = null
                    save.launch(if (export.content) "trollm-run-data-with-text.json" else "trollm-run-measurements.json")
                }) { Text(nativeString(R.string.save_file)) }
            },
            dismissButton = {
                TextButton(onClick = {
                    preview = null
                    exportLevel = if (export.content) DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                }) { Text(nativeString(R.string.back)) }
                TextButton(onClick = {
                    preview = null
                    scope.launch {
                        val result = catchingOperation {
                            val intent = withContext(Dispatchers.IO) {
                                DeviceDiagnostics.shareIntent(context, export.bytes, nativeString(R.string.share_run_data))
                            }
                            context.startActivity(intent)
                        }
                        if (result.isFailure) message = nativeMessage(R.string.run_data_could_not_be_shared)
                    }
                }) { Text(nativeString(R.string.share)) }
                if (receiver.isNotBlank()) TextButton(onClick = {
                    confirmSend = export
                    preview = null
                }) { Text(nativeString(R.string.send)) }
            },
        )
    }

    confirmSend?.let { export ->
        val target = receiver
        AlertDialog(
            onDismissRequest = { confirmSend = null },
            title = { Text(nativeString(R.string.send_run_data)) },
            text = {
                val level = if (export.content) DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                Text(nativeString(R.string.send_value_to_value_the_destination_will, level.label().lowercase(), target))
            },
            confirmButton = {
                TextButton(enabled = !busy, onClick = {
                    confirmSend = null
                    busy = true
                    scope.launch {
                        message = catchingOperation {
                            withContext(Dispatchers.IO) { DeviceDiagnostics.upload(context, target, export.bytes) }
                        }.fold({ created ->
                            stored = StoredExport(target, DeviceDiagnostics.sha256(export.bytes), export.content, export.hasReviewedCases)
                            if (created) nativeMessage(R.string.run_data_sent) else nativeMessage(R.string.the_destination_already_has_this_export)
                        }, { nativeMessage(R.string.run_data_could_not_be_sent) })
                        busy = false
                    }
                }) { Text(nativeString(R.string.send_f6f46)) }
            },
            dismissButton = { TextButton(onClick = { confirmSend = null }) { Text(nativeString(R.string.cancel)) } },
        )
    }

    val saved = stored
    delivery?.takeIf { saved != null && saved.origin == receiver }?.let { destination ->
        val selected = checkNotNull(saved)
        AlertDialog(
            onDismissRequest = { delivery = null },
            title = { Text(destination.label) },
            text = {
                Text(when (destination) {
                    EvidenceDelivery.METRICS -> nativeString(R.string.ask_value_to_publish_measurements_to_its, selected.origin)
                    EvidenceDelivery.CONTENT -> nativeString(R.string.ask_value_to_publish_measurements_and_the, selected.origin)
                    EvidenceDelivery.EVALUATION -> nativeString(R.string.ask_value_to_start_a_new_evaluation, selected.origin)
                })
            },
            confirmButton = {
                TextButton(enabled = !busy, onClick = {
                    delivery = null
                    busy = true
                    scope.launch {
                        message = catchingOperation {
                            withContext(Dispatchers.IO) {
                                DeviceDiagnostics.queueDelivery(context, selected.origin, selected.digest, destination.wire, destination.reviewedContent)
                            }
                        }.fold({ if (it) nativeMessage(R.string.delivery_queued) else nativeMessage(R.string.that_delivery_is_already_queued) },
                            { nativeMessage(R.string.the_receiver_did_not_queue_this_delivery) })
                        busy = false
                    }
                }) { Text(nativeString(R.string.confirm_delivery)) }
            },
            dismissButton = { TextButton(onClick = { delivery = null }) { Text(nativeString(R.string.cancel)) } },
        )
    }
    if (confirmDelete) AlertDialog(
        onDismissRequest = { confirmDelete = false },
        title = { Text(nativeString(R.string.delete_saved_run_data_28e2d)) },
        text = { Text(nativeString(R.string.this_removes_the_extra_details_trace_and)) },
        confirmButton = {
            TextButton(onClick = {
                confirmDelete = false
                scope.launch {
                    message = catchingOperation {
                        withContext(Dispatchers.IO) { runtime.deleteRunDiagnostic(runId) }
                    }.fold({ refresh++; nativeMessage(R.string.saved_run_data_deleted) }, { nativeMessage(R.string.saved_run_data_could_not_be_deleted) })
                }
            }) { Text(nativeString(R.string.delete)) }
        },
        dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text(nativeString(R.string.cancel)) } },
    )
    if (editReceiver) DiagnosticReceiverDialog(receiver, onClose = { editReceiver = false }, onUpdate = { receiver = it })
}

private data class ArchiveChoice(
    val workerId: String,
    val level: String,
    val state: String,
    val budget: String,
    val parts: List<String>,
    val omitted: Long,
    val bytes: Long,
    val quota: Long,
    val reviewedManifestSha256: String? = null,
)

private data class ArchiveFile(val name: String, val json: String)

private fun archiveChoices(json: String): List<ArchiveChoice> {
    val list = JSONArray(json)
    return (0 until list.length()).map { index ->
        val manifest = list.getJSONObject(index)
        val streams = manifest.getJSONObject("streams")
        val names = mutableListOf<String>()
        var omitted = 0L
        var bytes = 0L
        var quota = 0L
        for (key in streams.keys()) {
            val coverage = streams.getJSONObject(key)
            omitted += coverage.getLong("omitted")
            bytes += coverage.getLong("bytes")
            quota += coverage.getLong("quotaBytes")
            val parts = coverage.getJSONArray("parts")
            for (i in 0 until parts.length()) names.add(parts.getJSONObject(i).getString("file"))
        }
        ArchiveChoice(
            workerId = manifest.getString("workerId"),
            level = manifest.getString("level"),
            state = manifest.getString("workerState"),
            budget = manifest.getString("budget"),
            parts = names,
            omitted = omitted,
            bytes = bytes,
            quota = quota,
        )
    }
}

@Composable
private fun DiagnosticArchivePanel(
    runtime: TrollmRuntime, runId: String, active: Boolean, lastSeq: ULong?, refresh: Int,
    hasSummary: Boolean, activeCapture: Boolean, showDataHeading: Boolean, onDeleted: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var listing by remember(runtime, runId) {
        mutableStateOf<DiagnosticArchiveListing<ArchiveChoice>>(DiagnosticArchiveListing.Loading)
    }
    var selected by remember(runId) { mutableStateOf<ArchiveChoice?>(null) }
    var preview by remember(runId) { mutableStateOf<ArchiveFile?>(null) }
    var saving by remember(runId) { mutableStateOf<ArchiveFile?>(null) }
    var zipWorker by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var zipManifest by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var writingZip by remember(runId) { mutableStateOf(false) }
    var actionFeedback by remember(runId) { mutableStateOf<NativeMessage?>(null) }
    var archiveExpanded by rememberSaveable(runId) { mutableStateOf(false) }
    var confirmArchiveDelete by remember(runId) { mutableStateOf(false) }
    var unavailable by remember(runId) { mutableStateOf(false) }
    var savedArchivesKnown by remember(runtime, runId) { mutableStateOf(false) }
    val workerActive = active.takeIf { lastSeq != null }
    val stoppedSeq = lastSeq.takeIf { workerActive == false }
    LaunchedEffect(runtime, runId, workerActive, stoppedSeq, refresh) {
        val (failed, loaded) = if (workerActive == null) {
            unavailable to DiagnosticArchiveListing.Loading
        } else {
            catchingOperation {
                withContext(Dispatchers.IO) {
                    runtime.diagnosticArchiveFailed(runId) to loadDiagnosticArchiveListing(
                        workerActive,
                        // Match the existing native list guard, never generic Run errors.
                        isActiveRefusal = { it is TrollmException.Run && it.v1 == "diagnostic worker still active" },
                        listArchives = { archiveChoices(runtime.listDiagnosticArchives(runId)) },
                    )
                }
            }.getOrElse { unavailable to DiagnosticArchiveListing.Failed }
        }
        unavailable = failed
        listing = loaded
        if (loaded is DiagnosticArchiveListing.Ready) {
            savedArchivesKnown = loaded.archives.isNotEmpty()
        } else {
            selected = null
            preview = null
            confirmArchiveDelete = false
        }
    }
    val archives = if (workerActive == false) (listing as? DiagnosticArchiveListing.Ready)?.archives.orEmpty()
        else emptyList()
    val canReview by rememberUpdatedState(workerActive == false && listing is DiagnosticArchiveListing.Ready)
    val save = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/octet-stream") }) { uri ->
        val file = saving
        saving = null
        if (uri != null && file != null) {
            scope.launch {
                actionFeedback = catchingOperation {
                    withContext(Dispatchers.IO) {
                        checkNotNull(context.contentResolver.openOutputStream(uri, "w")).use {
                            it.write(file.json.toByteArray(Charsets.UTF_8))
                        }
                    }
                }.fold({ nativeMessage(R.string.saved_value, file.name) }, { nativeMessage(R.string.the_selected_part_could_not_be_saved) })
            }
        }
    }
    val saveZip = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/zip") }) { uri ->
        val workerId = zipWorker
        val pin = zipManifest
        zipWorker = null
        zipManifest = null
        if (uri == null) return@rememberLauncherForActivityResult
        if (workerId == null || pin == null || workerActive == true) {
            actionFeedback = nativeMessage(R.string.open_the_archive_and_try_saving_it)
            return@rememberLauncherForActivityResult
        }
        writingZip = true
        scope.launch {
            try {
                actionFeedback = catchingOperation {
                    withContext(Dispatchers.IO) {
                        checkNotNull(context.contentResolver.openOutputStream(uri, "wt")).use { output ->
                            DiagnosticArchiveZip.write(output, runId, workerId, pin,
                                readManifest = { runtime.readDiagnosticArchiveManifest(runId, workerId) },
                                readPart = { name -> runtime.readDiagnosticArchivePart(runId, workerId, name) })
                        }
                    }
                }.fold({ nativeMessage(R.string.archive_saved) }, { nativeMessage(R.string.export_did_not_finish_choose_a_new) })
            } finally {
                writingZip = false
            }
        }
    }
    val messages = diagnosticArchiveMessages(listing, activeCapture || hasSummary || savedArchivesKnown, actionFeedback?.text())
    if (unavailable || messages.isNotEmpty() || archives.isNotEmpty()) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (showDataHeading) SectionHeading(nativeString(R.string.saved_run_data))
            if (unavailable) Text(nativeString(R.string.the_detailed_archive_could_not_be_saved))
            messages.forEach { Text(it) }
            if (archives.isNotEmpty()) DisclosureRow(nativeString(R.string.detailed_archive_files), archiveExpanded) {
                archiveExpanded = !archiveExpanded
            }
            if (archives.isNotEmpty() && archiveExpanded) {
                archives.forEach { worker ->
                    val level = if (worker.level == "content") DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                    SecondaryAction(
                        nativeString(R.string.value_value_value_files_value, level.label(), worker.state, worker.parts.size, worker.workerId.take(8)),
                        enabled = canReview && saving == null && zipWorker == null && !writingZip,
                        onClick = {
                            scope.launch {
                                catchingOperation {
                                    withContext(Dispatchers.IO) { runtime.readDiagnosticArchiveManifest(runId, worker.workerId) }
                                }.onSuccess { raw ->
                                    if (canReview) selected = archiveChoices("[$raw]").single().copy(
                                        reviewedManifestSha256 = DiagnosticArchiveZip.fingerprint(raw),
                                    )
                                }.onFailure { actionFeedback = nativeMessage(R.string.the_selected_archive_could_not_be_opened) }
                            }
                        },
                    )
                }
                if (!hasSummary) SecondaryAction(
                    nativeString(R.string.delete_archive_files),
                    enabled = canReview && saving == null,
                    onClick = { confirmArchiveDelete = true },
                )
            }
        }
    }
    if (confirmArchiveDelete && canReview) AlertDialog(
        onDismissRequest = { confirmArchiveDelete = false },
        title = { Text(nativeString(R.string.delete_this_run_s_archive_files)) },
        text = { Text(nativeString(R.string.this_removes_the_trace_and_private_archives)) },
        confirmButton = {
            TextButton(onClick = {
                confirmArchiveDelete = false
                scope.launch {
                    actionFeedback = catchingOperation {
                        withContext(Dispatchers.IO) { runtime.deleteRunDiagnostic(runId) }
                    }.fold({ onDeleted(); nativeMessage(R.string.archive_files_deleted) }, { nativeMessage(R.string.archives_could_not_be_deleted) })
                }
            }) { Text(nativeString(R.string.delete)) }
        },
        dismissButton = { TextButton(onClick = { confirmArchiveDelete = false }) { Text(nativeString(R.string.cancel)) } },
    )
    val worker = selected
    if (worker != null && canReview && preview == null) {
        val names = listOf("manifest.json") + worker.parts
        AlertDialog(
            onDismissRequest = { selected = null },
            title = { Text(nativeString(R.string.review_archive_files)) },
            text = {
                Column {
                    Text(nativeString(R.string.value_value_of_value_bytes_used, worker.budget.replaceFirstChar { it.uppercaseChar() }, worker.bytes, worker.quota))
                    if (worker.omitted > 0) Text(nativeString(R.string.value_records_exceeded_the_storage_limit, worker.omitted))
                    Text(if (worker.level == "content") nativeString(R.string.the_zip_includes_measurements_and_saved_text)
                         else nativeString(R.string.the_zip_includes_saved_measurements))
                    LazyColumn(Modifier.heightIn(max = 320.dp)) {
                        items(names) { name ->
                            TextButton(onClick = {
                                scope.launch {
                                    catchingOperation {
                                        withContext(Dispatchers.IO) {
                                            val raw = runtime.readDiagnosticArchiveManifest(runId, worker.workerId)
                                            check(DiagnosticArchiveZip.fingerprint(raw) == worker.reviewedManifestSha256)
                                            if (name == "manifest.json") {
                                                raw
                                            } else {
                                                runtime.readDiagnosticArchivePart(runId, worker.workerId, name)
                                            }
                                        }
                                    }.onSuccess { if (canReview) preview = ArchiveFile(name, it) }
                                        .onFailure {
                                            actionFeedback = nativeMessage(R.string.that_file_is_missing_corrupt_or_unavailable)
                                            selected = null
                                        }
                                }
                            }) { Text(name) }
                        }
                    }
                }
            },
            confirmButton = {
                TextButton(enabled = !writingZip && zipWorker == null && worker.reviewedManifestSha256 != null, onClick = {
                    zipWorker = worker.workerId
                    zipManifest = worker.reviewedManifestSha256
                    try {
                        saveZip.launch("trollm-worker-${worker.workerId}.zip")
                        selected = null
                    } catch (_: android.content.ActivityNotFoundException) {
                        zipWorker = null
                        zipManifest = null
                        actionFeedback = nativeMessage(R.string.a_document_provider_could_not_be_opened)
                    }
                }) { Text(nativeString(R.string.save_all_as_zip)) }
            },
            dismissButton = { TextButton(onClick = { selected = null }) { Text(nativeString(R.string.done)) } },
        )
    }
    val file = preview
    if (file != null && canReview) {
        val lines = remember(file) { file.json.lineSequence().flatMap { it.chunked(512) }.toList() }
        AlertDialog(
            onDismissRequest = { preview = null },
            title = { Text(file.name) },
            text = {
                SecureDiagnosticDialog()
                Column {
                    Text(nativeString(R.string.review_this_file_for_private_information_before))
                    LazyColumn(Modifier.heightIn(max = 320.dp)) {
                        items(lines) { line -> Text(line, style = MaterialTheme.typography.bodySmall) }
                    }
                }
            },
            confirmButton = {
                TextButton(enabled = saving == null, onClick = {
                    saving = file
                    preview = null
                    save.launch(file.name)
                }) { Text(nativeString(R.string.save_file)) }
            },
            dismissButton = { TextButton(onClick = { preview = null }) { Text(nativeString(R.string.back)) } },
        )
    }
}

@Composable
private fun SecureDiagnosticDialog() {
    val view = LocalView.current
    val window = (view.parent as? DialogWindowProvider)?.window
    LaunchedEffect(window) {
        window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
    }
}

@Composable
internal fun DiagnosticReceiverDialog(current: String, onClose: () -> Unit, onUpdate: (String) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var target by remember { mutableStateOf(current) }
    var token by remember { mutableStateOf("") }
    var failure by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    val persist: (Boolean) -> Unit = { clear ->
        busy = true
        scope.launch {
            failure = catchingOperation {
                withContext(Dispatchers.IO) {
                    if (clear) DeviceDiagnostics.clearReceiver(context)
                    else DeviceDiagnostics.saveReceiver(context, target, token)
                }
            }.isFailure
            busy = false
            if (!failure) {
                onUpdate(DeviceDiagnostics.receiver(context))
                onClose()
            }
        }
    }
    AlertDialog(
        onDismissRequest = { if (!busy) onClose() },
        title = { Text(nativeString(R.string.export_destination)) },
        text = {
            SecureDiagnosticDialog()
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(value = target, onValueChange = { target = it }, enabled = !busy,
                    singleLine = true, label = { Text(nativeString(R.string.https_address)) })
                OutlinedTextField(value = token, onValueChange = { token = it }, enabled = !busy,
                    singleLine = true, visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), label = { Text(nativeString(R.string.bearer_token)) })
                if (failure) Text(nativeString(R.string.enter_a_valid_https_address_and_bearer))
            }
        },
        confirmButton = { Button(enabled = !busy && target.isNotBlank() && token.isNotBlank(), onClick = { persist(false) }) { Text(nativeString(R.string.save)) } },
        dismissButton = {
            if (current.isNotBlank()) TextButton(enabled = !busy, onClick = { persist(true) }) { Text(nativeString(R.string.remove)) }
            TextButton(enabled = !busy, onClick = onClose) { Text(nativeString(R.string.cancel)) }
        },
    )
}
