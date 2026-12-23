package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

import android.content.Context
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.trollm.app.ToolRecordingZip
import com.trollm.app.catchingOperation
import java.io.OutputStream
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import org.json.JSONObject
import uniffi.trollm_uniffi.PerfettoExport
import uniffi.trollm_uniffi.TrollmRuntime

internal fun traceCoverageMessage(info: JSONObject): String? {
    val incomplete = info.getLong("incompleteWorkers")
    val dropped = info.getLong("droppedBoundaries")
    val polls = info.getLong("droppedPolls")
    val messages = mutableListOf<String>()
    if (info.getBoolean("unavailable")) messages.add(nativeString(R.string.some_trace_data_could_not_be_recorded, english = "Some trace data could not be recorded or read."))
    if (incomplete > 0 || dropped > 0 || polls > 0) {
        messages.add(nativeString(R.string.partial_trace_incomplete_workers_value_known_dropped, incomplete, dropped, polls, english = "Partial trace · Incomplete workers %1\$s · Known dropped events %2\$s · Missed polls %3\$s"))
    }
    return messages.takeIf { it.isNotEmpty() }?.joinToString("\n")
}

internal fun writeTrace(output: OutputStream, nextChunk: () -> ByteArray) {
    var wroteData = false
    while (true) {
        check(!Thread.currentThread().isInterrupted)
        val chunk = nextChunk()
        if (chunk.isEmpty()) break
        output.write(chunk)
        wroteData = true
    }
    check(wroteData)
}

internal fun saveTraceFile(context: Context, uri: Uri, open: () -> PerfettoExport) {
    var complete = false
    try {
        open().use { export ->
            checkNotNull(context.contentResolver.openOutputStream(uri, "wt")).use { output ->
                writeTrace(output, export::nextChunk)
            }
        }
        complete = true
    } finally {
        if (!complete) ToolRecordingZip.removeIncompleteDestination(context, uri)
    }
}

@Composable
internal fun HardwareTimelineExport(runtime: TrollmRuntime, runId: String, active: Boolean?, refresh: Int) {
    val context = LocalContext.current.applicationContext
    val scope = rememberCoroutineScope()
    var workers by remember(runId, active, refresh) { mutableStateOf(emptyList<String>()) }
    var coverageInfo by remember(runId, active, refresh) { mutableStateOf<JSONObject?>(null) }
    var coverageFailed by remember(runId, active, refresh) { mutableStateOf(false) }
    val coverage = if (coverageFailed) nativeString(R.string.trace_information_could_not_be_read)
        else coverageInfo?.let(::traceCoverageMessage)
    var pendingRun by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var pendingWorker by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var message by remember(runId, refresh) { mutableStateOf<NativeMessage?>(null) }
    var saving by remember(runId) { mutableStateOf(false) }
    var expanded by rememberSaveable(runId) { mutableStateOf(false) }

    LaunchedEffect(runId, active, refresh) {
        if (active == true) return@LaunchedEffect
        catchingOperation {
            withContext(Dispatchers.IO) {
                val info = JSONObject(runtime.runPerfettoInfo(runId))
                runtime.listRunHardwareTimelines(runId) to info
            }
        }.onSuccess { (files, info) ->
            workers = files
            coverageInfo = info
            coverageFailed = false
        }.onFailure { coverageFailed = true }
    }

    fun save(uri: Uri?, worker: String?) {
        val requestedRun = pendingRun
        pendingRun = null
        pendingWorker = null
        if (uri == null || requestedRun != runId) return
        saving = true
        message = null
        scope.launch {
            try {
                message = catchingOperation {
                    runInterruptible(Dispatchers.IO) {
                        saveTraceFile(context, uri) {
                            if (worker == null) runtime.openRunPerfetto(runId)
                            else runtime.openRunHardwareTimeline(runId, worker)
                        }
                    }
                }.fold(
                    { if (worker == null) nativeMessage(R.string.perfetto_trace_saved) else nativeMessage(R.string.raw_timeline_saved) },
                    { nativeMessage(R.string.export_did_not_finish_choose_a_new) },
                )
            } finally {
                saving = false
            }
        }
    }

    val saveTrace = rememberLauncherForActivityResult(
        remember { CreateLocalEvidenceDocument("application/octet-stream") },
    ) { uri -> save(uri, null) }
    val saveRaw = rememberLauncherForActivityResult(
        remember { CreateLocalEvidenceDocument("application/x-ndjson") },
    ) { uri -> pendingWorker?.let { save(uri, it) } }

    if (workers.isEmpty() && coverage == null && message == null) return
    val enabled = active == false && !saving && pendingRun == null
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        SectionHeading(nativeString(R.string.perfetto_trace))
        coverage?.let { Text(it) }
        if (workers.isNotEmpty()) {
            Text(nativeString(R.string.includes_run_and_step_ids_tool_names))
            TimelineButton(runId, enabled) { runtime.runTimelineSummary(runId) }
            PerfettoViewerButton(runId, enabled, coverage) { runtime.openRunPerfetto(runId) }
            SecondaryAction(nativeString(R.string.save_perfetto_trace), enabled = enabled, onClick = {
                pendingRun = runId
                saveTrace.launch("trollm-$runId.pftrace")
            })
            DisclosureRow(nativeString(R.string.raw_timelines), expanded) { expanded = !expanded }
            if (expanded) workers.forEach { worker ->
                SecondaryAction(nativeString(R.string.save_jsonl_for_worker_value, worker.take(8)), enabled = enabled, onClick = {
                    pendingRun = runId
                    pendingWorker = worker
                    saveRaw.launch("trollm-hardware-${worker.take(8)}.jsonl")
                })
            }
        }
        if (saving) Text(nativeString(R.string.saving))
        message?.let { Text(it.text()) }
    }
}
