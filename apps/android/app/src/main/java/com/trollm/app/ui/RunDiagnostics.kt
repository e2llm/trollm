package com.trollm.app.ui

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
    DiagnosticLevel.OFF -> "Off"
    DiagnosticLevel.RECEIPTS -> "Measurements only"
    DiagnosticLevel.CONTENT -> "Measurements and text"
}

private fun DiagnosticLevel.description() = when (this) {
    DiagnosticLevel.OFF -> "Keep the answer and normal run history."
    DiagnosticLevel.RECEIPTS -> "Save a Perfetto trace with step timings, memory, temperature and battery readings."
    DiagnosticLevel.CONTENT -> "Save the trace and a separate record of prompts and replies, which may include inputs and tool results."
}

private fun DiagnosticArchiveBudget.label() = when (this) {
    DiagnosticArchiveBudget.COMPACT -> "Compact"
    DiagnosticArchiveBudget.EXTENDED -> "Extended"
}

internal fun traceStorageDescription(budget: DiagnosticArchiveBudget, level: DiagnosticLevel): String {
    val content = level == DiagnosticLevel.CONTENT
    val (trace, archive) = when (budget) {
        DiagnosticArchiveBudget.COMPACT -> 12 to (if (content) 5 else 1)
        DiagnosticArchiveBudget.EXTENDED -> 96 to (if (content) 64 else 4)
    }
    return "Up to $trace MiB for the timeline and $archive MiB for the archive per worker."
}

internal fun diagnosticCaptureCeiling(requested: String?): DiagnosticLevel = when (requested) {
    null, "content" -> DiagnosticLevel.CONTENT
    "receipts" -> DiagnosticLevel.RECEIPTS
    else -> DiagnosticLevel.OFF
}

internal fun resumeSetupReady(diagnosticBuild: Boolean, workerActive: Boolean, identityLoaded: Boolean): Boolean =
    !diagnosticBuild || workerActive || identityLoaded

internal const val SYSTEM_TRACE_DISCLOSURE =
    "If an authorized lab computer is recording an Android system trace for this app, " +
        "it can capture model phase names and temporary IDs."

@Composable
internal fun DiagnosticConsent(
    level: DiagnosticLevel, budget: DiagnosticArchiveBudget, enabled: Boolean, ceiling: DiagnosticLevel?,
    onChange: (DiagnosticLevel) -> Unit, onBudgetChange: (DiagnosticArchiveBudget) -> Unit,
) {
    var showStorage by remember { mutableStateOf(false) }
    val maximum = ceiling ?: DiagnosticLevel.OFF
    val effective = minOf(level, maximum)
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        DiagnosticSelector(
            title = "Save extra run details",
            controlLabel = "Save extra run details",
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
            Text("Extra details are off until the flow setup is verified.")
        } else if (ceiling == DiagnosticLevel.OFF) {
            Text("This flow keeps extra details off.")
        } else if (ceiling == DiagnosticLevel.RECEIPTS) {
            Text("This flow can save measurements only.")
        }
        if (effective != DiagnosticLevel.OFF) {
            Text("Saved in this app. Export the Perfetto trace from run history when the worker stops.",
                style = MaterialTheme.typography.bodySmall)
            DisclosureRow("Storage options", showStorage) { showStorage = !showStorage }
            if (showStorage) DiagnosticSelector(
                title = "Storage limit",
                controlLabel = "Storage limit",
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
                if (enabled) stateDescription = if (expanded) "Expanded" else "Collapsed"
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

private enum class EvidenceDelivery(val wire: String, val reviewedContent: Boolean, val label: String) {
    METRICS("mlflow", false, "Queue MLflow metrics"),
    CONTENT("mlflow", true, "Queue reviewed MLflow artifact"),
    EVALUATION("evalhub", false, "Queue a new EvalHub evaluation"),
}

/** Only captured build and model identities are used for historical recordings. */
internal fun reproductionSummary(report: JSONObject, build: DiagnosticBuildIdentity? = null): String {
    fun JSONObject.pin(name: String, length: Int = 64): String = optString(name)
        .takeIf { it.length == length && it.all { ch -> ch in '0'..'9' || ch in 'a'..'f' } } ?: "Unknown"
    val device = report.optJSONObject("device") ?: JSONObject()
    val models = report.optJSONArray("models") ?: JSONArray()
    return buildList {
        add("App APK SHA-256 · " + device.pin("apkSha256"))
        add("Source revision · " + device.pin("revision", 40))
        add("App version · " + (build?.appVersion ?: "Unknown"))
        add("Update code · " + (build?.appVersionCode?.toString() ?: "Unknown"))
        add("Editor revision · " + (build?.editorRevision ?: "Unknown"))
        add("Perfetto viewer revision · " + (build?.perfettoRevision ?: "Unknown"))
        add("Flow installation · " + report.pin("installationSha256"))
        add("Capture · " + when (report.optString("level")) {
            "content" -> "Measurements and text"
            "receipts" -> "Measurements only"
            "off" -> "Off"
            else -> "Unknown"
        })
        if (models.length() == 0) add("Model SHA-256 · Unknown")
        for (i in 0 until models.length()) {
            add("Model SHA-256 · " + (models.optJSONObject(i)?.pin("modelSha256") ?: "Unknown"))
        }
    }.joinToString("\n")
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
    var message by remember(runId) { mutableStateOf<String?>(null) }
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
            message = "Saved run data could not be read."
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
                }.fold({ "Export saved." }, { "Export could not be saved." })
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
            SectionHeading("Saved run data")
            if (activeCapture) Text("Extra details will be available here when the run pauses or ends.")
            if (checkpointFailed) Text("The latest run data could not be saved.")
            if (modelCheckRun && modelCheck == null) {
                SectionHeading("Model check")
                Text(when {
                    !checkpointRead -> "Checking for saved results."
                    activeCapture -> "A model check is in progress."
                    else -> "No measurements were saved for this model check."
                })
            }
            if (report != null) {
                if (active) Text("Showing extra details saved earlier in the run.")
                if (modelCheck != null) {
                    ModelCheckResults(report, modelCheck)
                }
                Text(if (hasText) DiagnosticLevel.CONTENT.label() else DiagnosticLevel.RECEIPTS.label())
                if (hasText) {
                    SecondaryAction("View prompts and replies", enabled = !active && !busy, onClick = {
                        busy = true
                        message = null
                        scope.launch {
                            catchingOperation {
                                withContext(Dispatchers.IO) {
                                    runtime.readRunDiagnostic(runId, true)?.let { savedModelCalls(JSONObject(it)) }.orEmpty()
                                }
                            }.onSuccess { capturedCalls = it }
                                .onFailure { message = "Saved prompts and replies could not be read." }
                            busy = false
                        }
                    })
                }
                SecondaryAction("Export run data…", enabled = !busy, onClick = {
                    message = null
                    exportLevel = DiagnosticLevel.RECEIPTS
                })
                HardwareObservationPanel(report)
                DisclosureRow("Reproduction details", reproduction) { reproduction = !reproduction }
                if (reproduction) SelectionContainer { Text(reproductionSummary(report, buildIdentity), style = MaterialTheme.typography.bodySmall) }
                DisclosureRow("More saved data options", moreOptions) { moreOptions = !moreOptions }
                if (moreOptions) {
                    SecondaryAction("Set up a destination", enabled = !busy, onClick = { editReceiver = true })
                    SecondaryAction("Delete saved run data", enabled = !active && !busy, destructive = true,
                        onClick = { confirmDelete = true })
                }
            }
            if (moreOptions && stored?.origin == receiver) {
                val saved = checkNotNull(stored)
                Text("The destination has a copy of this export.")
                EvidenceDelivery.entries.filter {
                    it != EvidenceDelivery.CONTENT || saved.content
                }.filter {
                    it != EvidenceDelivery.EVALUATION || saved.reviewedCases
                }.forEach { destination ->
                    SecondaryAction(destination.label, enabled = !busy, onClick = { delivery = destination })
                }
            }
            message?.let { Text(it) }
        }
    }
    DiagnosticArchivePanel(
        runtime, runId, active, lastSeq, refresh, report != null, activeCapture, !hasDataSection,
    ) { refresh++ }

    exportLevel?.let { selectedLevel ->
        val canIncludeText = hasText && !active
        AlertDialog(
            onDismissRequest = { exportLevel = null },
            title = { Text("Export run data") },
            text = {
                Column(Modifier.selectableGroup()) {
                    DiagnosticChoice(
                        DiagnosticLevel.RECEIPTS.label(), selectedLevel == DiagnosticLevel.RECEIPTS, true,
                        "Export timings, device information and available readings as JSON.",
                    ) { exportLevel = DiagnosticLevel.RECEIPTS }
                    if (hasText) DiagnosticChoice(
                        DiagnosticLevel.CONTENT.label(), selectedLevel == DiagnosticLevel.CONTENT, canIncludeText,
                        if (active) "Available after the run pauses or ends."
                        else "Also include saved prompts, replies and tool details.",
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
                                if (text == null) message = "No saved text is available."
                                else preview = ExportPreview(text, true)
                            }.onFailure { message = "Saved text could not be read." }
                            busy = false
                        }
                    } else {
                        receipts?.let { preview = ExportPreview(it, false) }
                    }
                }) { Text("Preview export") }
            },
            dismissButton = { TextButton(onClick = { exportLevel = null }) { Text("Cancel") } },
        )
    }

    val call = selectedCall
    val calls = capturedCalls
    if (call != null) {
        AlertDialog(
            onDismissRequest = { selectedCall = null },
            title = { Text("Prompt ${calls.orEmpty().indexOf(call) + 1}") },
            text = {
                SecureDiagnosticDialog()
                var showSettings by remember(call) { mutableStateOf(false) }
                val prompt = remember(call) { ((call.request.opt("prompt") as? String) ?: "Saved prompt unavailable.").chunked(512) }
                val reply = remember(call) { (call.response ?: "Original answer unavailable.").chunked(512) }
                LazyColumn(Modifier.heightIn(max = 360.dp)) {
                    item { Text("Saved prompt", style = MaterialTheme.typography.titleSmall) }
                    items(prompt) { line ->
                        SelectionContainer { Text(line, style = MaterialTheme.typography.bodySmall) }
                    }
                    item { Text("Original answer", style = MaterialTheme.typography.titleSmall) }
                    items(reply) { line ->
                        SelectionContainer { Text(line, style = MaterialTheme.typography.bodySmall) }
                    }
                    item { DisclosureRow("Call settings", showSettings) { showSettings = !showSettings } }
                    if (showSettings) {
                        item { Text("Event number ${call.eventSeq}") }
                        val settings = JSONObject(call.request.toString()).apply { remove("prompt") }.toString(2)
                        items(settings.lineSequence().flatMap { it.chunked(512) }.toList()) { line ->
                            SelectionContainer { Text(line, style = MaterialTheme.typography.bodySmall) }
                        }
                    }
                    if (!call.canRequestReplay) item { Text("This saved prompt can’t be run again.") }
                }
            },
            confirmButton = {
                if (call.canRequestReplay) TextButton(enabled = !active, onClick = {
                    selectedCall = null
                    capturedCalls = null
                    onCapturedReplay(call.eventSeq)
                }) { Text("Run this prompt again…") }
            },
            dismissButton = { TextButton(onClick = { selectedCall = null }) { Text("Back") } },
        )
    } else if (calls != null) {
        AlertDialog(
            onDismissRequest = { capturedCalls = null },
            title = { Text("Saved prompts and replies") },
            text = {
                SecureDiagnosticDialog()
                LazyColumn(Modifier.heightIn(max = 360.dp)) {
                    if (calls.isEmpty()) item { Text("No prompts were saved.") }
                    itemsIndexed(calls) { index, saved ->
                        SecondaryAction("Prompt ${index + 1}", onClick = { selectedCall = saved })
                    }
                }
            },
            confirmButton = { TextButton(onClick = { capturedCalls = null }) { Text("Close") } },
        )
    }

    preview?.let { export ->
        AlertDialog(
            onDismissRequest = { preview = null },
            title = { Text("Preview run data") },
            text = {
                if (export.content) SecureDiagnosticDialog()
                var showFile by remember(export) { mutableStateOf(export.content) }
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    val level = if (export.content) DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                    Text(level.label(), style = MaterialTheme.typography.titleSmall)
                    Text(if (export.content) "Review the text for private information before sharing."
                         else "Includes timings, model and device information, and available device readings.")
                    Text("JSON file · ${export.bytes.size} bytes")
                    DisclosureRow("File contents", showFile) { showFile = !showFile }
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
                }) { Text("Save file") }
            },
            dismissButton = {
                TextButton(onClick = {
                    preview = null
                    exportLevel = if (export.content) DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                }) { Text("Back") }
                TextButton(onClick = {
                    preview = null
                    scope.launch {
                        val result = catchingOperation {
                            val intent = withContext(Dispatchers.IO) {
                                DeviceDiagnostics.shareIntent(context, export.bytes, "Share run data")
                            }
                            context.startActivity(intent)
                        }
                        if (result.isFailure) message = "Run data could not be shared."
                    }
                }) { Text("Share…") }
                if (receiver.isNotBlank()) TextButton(onClick = {
                    confirmSend = export
                    preview = null
                }) { Text("Send…") }
            },
        )
    }

    confirmSend?.let { export ->
        val target = receiver
        AlertDialog(
            onDismissRequest = { confirmSend = null },
            title = { Text("Send run data?") },
            text = {
                val level = if (export.content) DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                Text("Send ${level.label().lowercase()} to $target. The destination will keep a copy.")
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
                            if (created) "Run data sent." else "The destination already has this export."
                        }, { "Run data could not be sent." })
                        busy = false
                    }
                }) { Text("Send") }
            },
            dismissButton = { TextButton(onClick = { confirmSend = null }) { Text("Cancel") } },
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
                    EvidenceDelivery.METRICS -> "Ask ${selected.origin} to publish measurements to its configured MLflow experiment."
                    EvidenceDelivery.CONTENT -> "Ask ${selected.origin} to publish measurements and the text you reviewed to its configured MLflow experiment."
                    EvidenceDelivery.EVALUATION -> "Ask ${selected.origin} to start a new evaluation using its approved staged case pack and model. The phone's responses stay in the stored archive."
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
                        }.fold({ if (it) "Delivery queued." else "That delivery is already queued." },
                            { "The receiver did not queue this delivery." })
                        busy = false
                    }
                }) { Text("Confirm delivery") }
            },
            dismissButton = { TextButton(onClick = { delivery = null }) { Text("Cancel") } },
        )
    }
    if (confirmDelete) AlertDialog(
        onDismissRequest = { confirmDelete = false },
        title = { Text("Delete saved run data?") },
        text = { Text("This removes the extra details, trace and archive files from this app. Exported copies stay where you sent or saved them.") },
        confirmButton = {
            TextButton(onClick = {
                confirmDelete = false
                scope.launch {
                    message = catchingOperation {
                        withContext(Dispatchers.IO) { runtime.deleteRunDiagnostic(runId) }
                    }.fold({ refresh++; "Saved run data deleted." }, { "Saved run data could not be deleted." })
                }
            }) { Text("Delete") }
        },
        dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } },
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
    var actionFeedback by remember(runId) { mutableStateOf<String?>(null) }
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
                }.fold({ "Saved ${file.name}." }, { "The selected part could not be saved." })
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
            actionFeedback = "Open the archive and try saving it again."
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
                }.fold({ "Archive saved." }, { "Export did not finish. Choose a new file and try again." })
            } finally {
                writingZip = false
            }
        }
    }
    val messages = diagnosticArchiveMessages(listing, activeCapture || hasSummary || savedArchivesKnown, actionFeedback)
    if (unavailable || messages.isNotEmpty() || archives.isNotEmpty()) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (showDataHeading) SectionHeading("Saved run data")
            if (unavailable) Text("The detailed archive could not be saved. Check app storage or delete an older archive.")
            messages.forEach { Text(it) }
            if (archives.isNotEmpty()) DisclosureRow("Detailed archive files", archiveExpanded) {
                archiveExpanded = !archiveExpanded
            }
            if (archives.isNotEmpty() && archiveExpanded) {
                archives.forEach { worker ->
                    val level = if (worker.level == "content") DiagnosticLevel.CONTENT else DiagnosticLevel.RECEIPTS
                    SecondaryAction(
                        "${level.label()} · ${worker.state} · ${worker.parts.size} files · ${worker.workerId.take(8)}",
                        enabled = canReview && saving == null && zipWorker == null && !writingZip,
                        onClick = {
                            scope.launch {
                                catchingOperation {
                                    withContext(Dispatchers.IO) { runtime.readDiagnosticArchiveManifest(runId, worker.workerId) }
                                }.onSuccess { raw ->
                                    if (canReview) selected = archiveChoices("[$raw]").single().copy(
                                        reviewedManifestSha256 = DiagnosticArchiveZip.fingerprint(raw),
                                    )
                                }.onFailure { actionFeedback = "The selected archive could not be opened." }
                            }
                        },
                    )
                }
                if (!hasSummary) SecondaryAction(
                    "Delete archive files",
                    enabled = canReview && saving == null,
                    onClick = { confirmArchiveDelete = true },
                )
            }
        }
    }
    if (confirmArchiveDelete && canReview) AlertDialog(
        onDismissRequest = { confirmArchiveDelete = false },
        title = { Text("Delete this run’s archive files?") },
        text = { Text("This removes the trace and private archives from this app. Exported files stay with their destinations.") },
        confirmButton = {
            TextButton(onClick = {
                confirmArchiveDelete = false
                scope.launch {
                    actionFeedback = catchingOperation {
                        withContext(Dispatchers.IO) { runtime.deleteRunDiagnostic(runId) }
                    }.fold({ onDeleted(); "Archive files deleted." }, { "Archives could not be deleted." })
                }
            }) { Text("Delete") }
        },
        dismissButton = { TextButton(onClick = { confirmArchiveDelete = false }) { Text("Cancel") } },
    )
    val worker = selected
    if (worker != null && canReview && preview == null) {
        val names = listOf("manifest.json") + worker.parts
        AlertDialog(
            onDismissRequest = { selected = null },
            title = { Text("Review archive files") },
            text = {
                Column {
                    Text("${worker.budget.replaceFirstChar { it.uppercaseChar() }} · ${worker.bytes} of ${worker.quota} bytes used")
                    if (worker.omitted > 0) Text("${worker.omitted} records exceeded the storage limit.")
                    Text(if (worker.level == "content") "The ZIP includes measurements and saved text. Review the files before sharing."
                         else "The ZIP includes saved measurements.")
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
                                            actionFeedback = "That file is missing, corrupt or unavailable."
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
                        actionFeedback = "A document provider could not be opened."
                    }
                }) { Text("Save all as ZIP") }
            },
            dismissButton = { TextButton(onClick = { selected = null }) { Text("Done") } },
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
                    Text("Review this file for private information before sharing.")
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
                }) { Text("Save file") }
            },
            dismissButton = { TextButton(onClick = { preview = null }) { Text("Back") } },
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
        title = { Text("Export destination") },
        text = {
            SecureDiagnosticDialog()
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(value = target, onValueChange = { target = it }, enabled = !busy,
                    singleLine = true, label = { Text("HTTPS address") })
                OutlinedTextField(value = token, onValueChange = { token = it }, enabled = !busy,
                    singleLine = true, visualTransformation = PasswordVisualTransformation(),
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), label = { Text("Bearer token") })
                if (failure) Text("Enter a valid HTTPS address and bearer token.")
            }
        },
        confirmButton = { Button(enabled = !busy && target.isNotBlank() && token.isNotBlank(), onClick = { persist(false) }) { Text("Save") } },
        dismissButton = {
            if (current.isNotBlank()) TextButton(enabled = !busy, onClick = { persist(true) }) { Text("Remove") }
            TextButton(enabled = !busy, onClick = onClose) { Text("Cancel") }
        },
    )
}
