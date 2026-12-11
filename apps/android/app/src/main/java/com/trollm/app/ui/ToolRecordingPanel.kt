package com.trollm.app.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.text.selection.SelectionContainer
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
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import com.trollm.app.ToolRecordingZip
import com.trollm.app.catchingOperation
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.TrollmRuntime

private data class RecordingReview(val journalSha256: String, val fileCount: Int, val bytes: ULong)

@Composable
internal fun ToolRecordingPanel(runtime: TrollmRuntime, runId: String, closed: Boolean) {
    val context = LocalContext.current.applicationContext
    val scope = rememberCoroutineScope()
    var available by remember(runtime, runId, closed) { mutableStateOf(false) }
    var review by remember(runId) { mutableStateOf<RecordingReview?>(null) }
    var reviewedPin by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var busy by remember(runId) { mutableStateOf(false) }
    var feedback by rememberSaveable(runId) { mutableStateOf<String?>(null) }

    LaunchedEffect(runtime, runId, closed) {
        if (closed) available = catchingOperation {
            withContext(Dispatchers.IO) { runtime.toolRecordingAvailable(runId) }
        }.getOrDefault(false)
    }

    val save = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/zip") }) { uri ->
        val pin = reviewedPin
        reviewedPin = null
        if (uri != null) {
            busy = true
            scope.launch(start = CoroutineStart.UNDISPATCHED) {
                val enteredIo = AtomicBoolean(false)
                try {
                    feedback = catchingOperation {
                        runInterruptible(Dispatchers.IO) {
                            enteredIo.set(true)
                            if (pin == null) {
                                ToolRecordingZip.removeIncompleteDestination(context, uri)
                                error("No reviewed pin")
                            }
                            ToolRecordingZip.save(context, runtime, runId, pin, uri)
                        }
                    }.fold(
                        { "Tool recording saved. Keep the journal SHA-256 separately." },
                        { "The tool recording could not be saved. Remove any incomplete file from the destination." },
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

    if (!closed || !available) return
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SecondaryAction("Review tool recording", enabled = !busy && reviewedPin == null, onClick = {
            busy = true
            feedback = null
            scope.launch {
                try {
                    catchingOperation {
                        withContext(Dispatchers.IO) {
                            val entries = runtime.prepareToolRecordingExport(runId, null).entries()
                            RecordingReview(entries.first().sha256, entries.size, entries.fold(0uL) { sum, entry -> sum + entry.byteCount })
                        }
                    }.onSuccess { review = it }.onFailure {
                        feedback = "This tool recording could not be verified."
                    }
                } finally {
                    busy = false
                }
            }
        })
        feedback?.let { Text(it) }
    }

    val selected = review ?: return
    AlertDialog(
        onDismissRequest = { if (!busy && reviewedPin == null) review = null },
        title = { Text("Save tool recording") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("The ZIP contains the original run journal and verified tool arguments, results and their saved evidence. They can contain private data.")
                Text("${selected.fileCount} files · ${selected.bytes} bytes before compression")
                Text("Keep this journal SHA-256 separately. Use it to verify the recording on your workstation.")
                SelectionContainer {
                    Text(selected.journalSha256, fontFamily = FontFamily.Monospace,
                        style = MaterialTheme.typography.bodySmall)
                }
                if (busy) Text("Saving tool recording…")
                feedback?.let { Text(it) }
            }
        },
        confirmButton = {
            TextButton(enabled = !busy && reviewedPin == null, onClick = {
                reviewedPin = selected.journalSha256
                catchingOperation { save.launch("trollm-tool-recording-$runId.zip") }.onFailure {
                    reviewedPin = null
                    feedback = "Choose a local destination to save the recording."
                }
            }) { Text("Save ZIP") }
        },
        dismissButton = {
            TextButton(enabled = !busy && reviewedPin == null, onClick = { review = null }) { Text("Close") }
        },
    )
}
