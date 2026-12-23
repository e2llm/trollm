package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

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
import androidx.compose.ui.text.style.TextDirection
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
    var feedback by remember(runId) { mutableStateOf<NativeMessage?>(null) }

    fun ownerAllowed() = !SingleFlowStore(context).configured()

    fun reviewFailed() {
        review = null
        revealed = null
        artifact = null
        feedback = nativeMessage(R.string.the_tool_recording_changed_or_could_not)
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
                                error(nativeString(R.string.no_owner_review))
                            }
                            ToolRecordingZip.save(context, runtime, runId, reviewed.entries, uri)
                        }
                    }.fold(
                        { nativeMessage(R.string.tool_recording_saved_keep_the_journal_sha) },
                        { nativeMessage(R.string.the_tool_recording_could_not_be_saved) },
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
        SecondaryAction(nativeString(R.string.review_tool_recording), enabled = !busy && pendingSave == null, onClick = {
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
        feedback?.let { Text(it.text()) }
    }

    val selected = review ?: return
    AlertDialog(
        onDismissRequest = { if (!busy && pendingSave == null) review = null },
        title = { Text(nativeString(R.string.review_tool_recording)) },
        text = {
            Column(
                modifier = Modifier.heightIn(max = 440.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(nativeString(R.string.the_zip_contains_the_original_run_journal))
                Text(nativeString(R.string.value_files_value_bytes_before_compression, selected.entries.size, selected.bytes))
                Text(nativeString(R.string.keep_this_journal_sha_256_separately_use))
                SelectionContainer {
                    Text(selected.journalSha256, fontFamily = FontFamily.Monospace,
                        style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Ltr))
                }
                val detail = revealed
                if (detail == null) {
                    if (selected.calls.isEmpty()) Text(nativeString(R.string.no_individual_calls_were_retained_for_preview))
                    if (selected.omittedRows > 0u) Text(
                        nativeString(R.string.value_additional_call_records_are_omitted_from, selected.omittedRows)
                    )
                    selected.calls.drop(page * CALLS_PER_PAGE).take(CALLS_PER_PAGE).forEach { call ->
                        Text("#${call.sequence} · ${call.tool}", style = MaterialTheme.typography.titleSmall.copy(textDirection = TextDirection.Ltr))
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
                            }) { Text(nativeString(R.string.reveal_arguments_and_result)) }
                        }
                    }
                    if (selected.calls.size > CALLS_PER_PAGE) Row {
                        TextButton(enabled = page > 0 && !busy, onClick = { page-- }) { Text(nativeString(R.string.previous)) }
                        TextButton(enabled = (page + 1) * CALLS_PER_PAGE < selected.calls.size && !busy,
                            onClick = { page++ }) { Text(nativeString(R.string.next)) }
                    }
                } else {
                    TextButton(enabled = !busy, onClick = { revealed = null; artifact = null }) {
                        Text(nativeString(R.string.hide_call_details))
                    }
                    Text("#${detail.call.sequence} · ${detail.call.tool}", style = MaterialTheme.typography.titleSmall.copy(textDirection = TextDirection.Ltr))
                    RecordingPreview(nativeString(R.string.effective_tool_arguments), detail.preview.arguments)
                    RecordingPreview(nativeString(R.string.gateway_result), detail.preview.result)
                    detail.preview.artifacts.forEachIndexed { index, entry ->
                        Text(nativeString(R.string.value_value_bytes, entry.name, entry.byteCount), style = MaterialTheme.typography.bodySmall)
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
                        }) { Text(nativeString(R.string.reveal_saved_result_artifact)) }
                        artifact?.takeIf { it.first == index }?.let {
                            RecordingPreview(nativeString(R.string.original_artifact), it.second)
                        }
                    }
                }
                if (busy) Text(nativeString(R.string.checking_reviewed_recording))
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
                    feedback = nativeMessage(R.string.choose_a_local_destination_to_save_the)
                }
            }) { Text(nativeString(R.string.save_zip)) }
        },
        dismissButton = {
            TextButton(enabled = !busy && pendingSave == null, onClick = {
                review = null
                revealed = null
                artifact = null
            }) { Text(nativeString(R.string.close)) }
        },
    )
}

@Composable
private fun RecordingPreview(label: String, preview: ToolRecordingPreviewText?) {
    Text(label, style = MaterialTheme.typography.titleSmall)
    when {
        preview == null -> Text(nativeString(R.string.omitted_from_the_retained_call_evidence))
        preview.binary -> Text(nativeString(R.string.binary_data_value_bytes_included_in_the, preview.byteCount))
        else -> {
            Text(if (preview.truncated) nativeString(R.string.truncated_preview_value_total_bytes, preview.byteCount)
                else nativeString(R.string.value_bytes, preview.byteCount))
            val value = preview.text.orEmpty()
            if (value.isEmpty()) Text(nativeString(R.string.empty), style = MaterialTheme.typography.bodySmall)
            else SelectionContainer {
                // Keep code/JSON left-to-right while giving plain result prose its own direction.
                val start = value.trimStart()
                val direction = if (start.startsWith('{') || start.startsWith('[')) TextDirection.Ltr else TextDirection.Content
                Text(value, fontFamily = FontFamily.Monospace,
                    style = MaterialTheme.typography.bodySmall.copy(textDirection = direction))
            }
        }
    }
}
