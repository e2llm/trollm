package com.trollm.app.ui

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
    if (info.getBoolean("unavailable")) messages.add("Some trace data could not be recorded or read.")
    if (incomplete > 0 || dropped > 0 || polls > 0) {
        messages.add("Partial trace · Incomplete workers $incomplete · Known dropped events $dropped · Missed polls $polls")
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
    var coverage by remember(runId, active, refresh) { mutableStateOf<String?>(null) }
    var pendingRun by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var pendingWorker by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var message by remember(runId, refresh) { mutableStateOf<String?>(null) }
    var saving by remember(runId) { mutableStateOf(false) }
    var expanded by rememberSaveable(runId) { mutableStateOf(false) }

    LaunchedEffect(runId, active, refresh) {
        if (active == true) return@LaunchedEffect
        catchingOperation {
            withContext(Dispatchers.IO) {
                val info = JSONObject(runtime.runPerfettoInfo(runId))
                runtime.listRunHardwareTimelines(runId) to traceCoverageMessage(info)
            }
        }.onSuccess { (files, warning) ->
            workers = files
            coverage = warning
        }.onFailure { coverage = "Trace information could not be read." }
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
                    { if (worker == null) "Perfetto trace saved." else "Raw timeline saved." },
                    { "Export did not finish. Choose a new file and try again." },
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
        SectionHeading("Perfetto trace")
        coverage?.let { Text(it) }
        if (workers.isNotEmpty()) {
            Text("Includes run and step IDs, tool names, model digests, timings and device readings from all recorded workers.")
            TimelineButton(runId, enabled) { runtime.runTimelineSummary(runId) }
            PerfettoViewerButton(runId, enabled, coverage) { runtime.openRunPerfetto(runId) }
            SecondaryAction("Save Perfetto trace…", enabled = enabled, onClick = {
                pendingRun = runId
                saveTrace.launch("trollm-$runId.pftrace")
            })
            DisclosureRow("Raw timelines", expanded) { expanded = !expanded }
            if (expanded) workers.forEach { worker ->
                SecondaryAction("Save JSONL for worker ${worker.take(8)}…", enabled = enabled, onClick = {
                    pendingRun = runId
                    pendingWorker = worker
                    saveRaw.launch("trollm-hardware-${worker.take(8)}.jsonl")
                })
            }
        }
        if (saving) Text("Saving…")
        message?.let { Text(it) }
    }
}
