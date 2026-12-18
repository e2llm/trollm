package com.trollm.app.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import com.trollm.app.SingleFlowStore
import com.trollm.app.ToolRecordingZip
import com.trollm.app.catchingOperation
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.ToolRecordingCallInfo
import uniffi.trollm_uniffi.ToolRecordingCallPreview
import uniffi.trollm_uniffi.ToolRecordingExport
import uniffi.trollm_uniffi.ToolRecordingExportEntry
import uniffi.trollm_uniffi.ToolRecordingPreviewText
import uniffi.trollm_uniffi.TrollmRuntime

private const val CALLS_PER_PAGE = 12

private data class RecordingReview(
    val export: ToolRecordingExport,
    val entries: List<ToolRecordingExportEntry>,
    val calls: List<ToolRecordingCallInfo>,
    val omittedRows: UInt,
) {
    val journalSha256: String get() = entries.first().sha256
    val bytes: ULong get() = entries.fold(0uL) { sum, entry -> sum + entry.byteCount }
}

private data class RevealedCall(val call: ToolRecordingCallInfo, val preview: ToolRecordingCallPreview)

@Composable
internal fun ToolRecordingPanel(runtime: TrollmRuntime, runId: String, closed: Boolean) {
    val context = LocalContext.current.applicationContext
    val scope = rememberCoroutineScope()
    // Preview state is deliberately process-local, including the reviewed entry
    // list. If the picker returns after process death, require another review.
    var available by remember(runtime, runId, closed) { mutableStateOf(false) }
    var review by remember(runtime, runId, closed) { mutableStateOf<RecordingReview?>(null) }
    var pendingSave by remember(runtime, runId, closed) { mutableStateOf<RecordingReview?>(null) }
    var revealed by remember(review) { mutableStateOf<RevealedCall?>(null) }
    var artifact by remember(revealed) { mutableStateOf<Pair<Int, ToolRecordingPreviewText>?>(null) }
    var page by remember(review) { mutableStateOf(0) }
    var busy by remember(runId) { mutableStateOf(false) }
    var feedback by remember(runId) { mutableStateOf<String?>(null) }

    fun ownerAllowed() = !SingleFlowStore(context).configured()

    fun reviewFailed() {
        review = null
        revealed = null
        artifact = null
        feedback = "The tool recording changed or could not be verified. Review it again."
    }

    LaunchedEffect(runtime, runId, closed) {
        if (closed && ownerAllowed()) available = catchingOperation {
            withContext(Dispatchers.IO) { runtime.toolRecordingAvailable(runId) }
        }.getOrDefault(false)
    }

    val save = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/zip") }) { uri ->
        val reviewed = pendingSave
        pendingSave = null
        if (uri != null) {
            // Close the review before using the external picker result; a
            // successful save or any failure requires a fresh review next time.
            review = null
            revealed = null
            artifact = null
            busy = true
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                val enteredIo = AtomicBoolean(false)
                try {
                    feedback = catchingOperation {
                        runInterruptible(Dispatchers.IO) {
                            enteredIo.set(true)
                            if (reviewed == null || !ownerAllowed()) {
                                ToolRecordingZip.removeIncompleteDestination(context, uri)
                                error("No owner review")
                            }
                            ToolRecordingZip.save(context, runtime, runId, reviewed.entries, uri)
                        }
                    }.fold(
                        { "Tool recording saved. Keep the journal SHA-256 separately." },
                        { "The tool recording could not be saved. Review it again before saving." },
                    )
                } finally {
                    if (!enteredIo.get()) withContext(NonCancellable + Dispatchers.IO) {
                        ToolRecordingZip.removeIncompleteDestination(context, uri)
                    }
                    busy = false
                }
            }
        }
    }

    if (!closed || !available || !ownerAllowed()) return
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SecondaryAction("Review tool recording", enabled = !busy && pendingSave == null, onClick = {
            busy = true
            feedback = null
            scope.launch {
                try {
                    catchingOperation {
                        withContext(Dispatchers.IO) {
                            check(ownerAllowed())
                            val export = runtime.prepareToolRecordingExport(runId, null)
                            RecordingReview(export, export.entries(), export.calls(), export.omittedRows())
                        }
                    }.onSuccess { review = it }.onFailure { reviewFailed() }
                } finally {
                    busy = false
                }
            }
        })
        feedback?.let { Text(it) }
    }

    val selected = review ?: return
    AlertDialog(
        onDismissRequest = { if (!busy && pendingSave == null) review = null },
        title = { Text("Review tool recording") },
        text = {
            Column(
                modifier = Modifier.heightIn(max = 440.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text("The ZIP contains the original run journal and verified tool arguments, results and their saved evidence. They can contain private data.")
                Text("${selected.entries.size} files · ${selected.bytes} bytes before compression")
                Text("Keep this journal SHA-256 separately. Use it to verify the recording on your workstation.")
                SelectionContainer {
                    Text(selected.journalSha256, fontFamily = FontFamily.Monospace,
                        style = MaterialTheme.typography.bodySmall)
                }
                val detail = revealed
                if (detail == null) {
                    if (selected.calls.isEmpty()) Text("No individual calls were retained for preview.")
                    if (selected.omittedRows > 0u) Text(
                        "${selected.omittedRows} additional call records are omitted from this preview. The full journal is included in the ZIP."
                    )
                    selected.calls.drop(page * CALLS_PER_PAGE).take(CALLS_PER_PAGE).forEach { call ->
                        Text("#${call.sequence} · ${call.tool}", style = MaterialTheme.typography.titleSmall)
                        call.omittedReason?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                        if (call.requestAvailable || call.resultAvailable) {
                            TextButton(enabled = !busy, onClick = {
                                busy = true
                                scope.launch {
                                    try {
                                        catchingOperation {
                                            runInterruptible(Dispatchers.IO) {
                                                check(ownerAllowed())
                                                selected.export.revealCall(call.sequence)
                                            }
                                        }.onSuccess { revealed = RevealedCall(call, it) }
                                            .onFailure { reviewFailed() }
                                    } finally {
                                        busy = false
                                    }
                                }
                            }) { Text("Reveal arguments and result") }
                        }
                    }
                    if (selected.calls.size > CALLS_PER_PAGE) Row {
                        TextButton(enabled = page > 0 && !busy, onClick = { page-- }) { Text("Previous") }
                        TextButton(enabled = (page + 1) * CALLS_PER_PAGE < selected.calls.size && !busy,
                            onClick = { page++ }) { Text("Next") }
                    }
                } else {
                    TextButton(enabled = !busy, onClick = { revealed = null; artifact = null }) {
                        Text("Hide call details")
                    }
                    Text("#${detail.call.sequence} · ${detail.call.tool}", style = MaterialTheme.typography.titleSmall)
                    RecordingPreview("Effective tool arguments", detail.preview.arguments)
                    RecordingPreview("Gateway result", detail.preview.result)
                    detail.preview.artifacts.forEachIndexed { index, entry ->
                        Text("${entry.name} · ${entry.byteCount} bytes", style = MaterialTheme.typography.bodySmall)
                        TextButton(enabled = !busy, onClick = {
                            busy = true
                            scope.launch {
                                try {
                                    catchingOperation {
                                        runInterruptible(Dispatchers.IO) {
                                            check(ownerAllowed())
                                            selected.export.revealArtifact(detail.call.sequence, index.toUInt())
                                        }
                                    }.onSuccess { artifact = index to it }.onFailure { reviewFailed() }
                                } finally {
                                    busy = false
                                }
                            }
                        }) { Text("Reveal saved result artifact") }
                        artifact?.takeIf { it.first == index }?.let {
                            RecordingPreview("Original artifact", it.second)
                        }
                    }
                }
                if (busy) Text("Checking reviewed recording…")
            }
        },
        confirmButton = {
            TextButton(enabled = !busy && pendingSave == null, onClick = {
                pendingSave = selected
                catchingOperation {
                    check(ownerAllowed())
                    save.launch("trollm-tool-recording-$runId.zip")
                }.onFailure {
                    pendingSave = null
                    feedback = "Choose a local destination to save the recording."
                }
            }) { Text("Save ZIP") }
        },
        dismissButton = {
            TextButton(enabled = !busy && pendingSave == null, onClick = {
                review = null
                revealed = null
                artifact = null
            }) { Text("Close") }
        },
    )
}

@Composable
private fun RecordingPreview(label: String, preview: ToolRecordingPreviewText?) {
    Text(label, style = MaterialTheme.typography.titleSmall)
    when {
        preview == null -> Text("Omitted from the retained call evidence.")
        preview.binary -> Text("Binary data · ${preview.byteCount} bytes. Included in the ZIP.")
        else -> {
            Text(if (preview.truncated) "Truncated preview · ${preview.byteCount} total bytes"
                else "${preview.byteCount} bytes")
            SelectionContainer {
                Text(preview.text?.ifEmpty { "(empty)" }.orEmpty(), fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall)
            }
        }
    }
}
