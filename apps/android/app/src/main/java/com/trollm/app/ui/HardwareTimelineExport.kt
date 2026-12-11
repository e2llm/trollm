package com.trollm.app.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.platform.LocalContext
import com.trollm.app.catchingOperation
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.TrollmRuntime

@Composable
internal fun HardwareTimelineExport(runtime: TrollmRuntime, runId: String, active: Boolean, refresh: Int) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var workers by remember(runId) { mutableStateOf(emptyList<String>()) }
    var pendingWorker by rememberSaveable(runId) { mutableStateOf<String?>(null) }
    var message by remember(runId) { mutableStateOf<String?>(null) }
    var saving by remember(runId) { mutableStateOf(false) }

    LaunchedEffect(runId, active, refresh) {
        workers = withContext(Dispatchers.IO) {
            catchingOperation { runtime.listRunHardwareTimelines(runId) }.getOrDefault(emptyList())
        }
    }
    val save = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/x-ndjson") }) { uri ->
        val worker = pendingWorker
        pendingWorker = null
        if (uri != null && worker != null) {
            scope.launch {
                saving = true
                message = catchingOperation {
                    withContext(Dispatchers.IO) {
                        val bytes = runtime.readRunHardwareTimeline(runId, worker)
                        checkNotNull(context.contentResolver.openOutputStream(uri, "w")).use { it.write(bytes) }
                    }
                }.fold({ "Hardware timeline saved." }, { "Hardware timeline could not be saved." })
                saving = false
            }
        }
    }
    if (workers.isNotEmpty()) {
        Text("Hardware timelines contain run and step IDs, model digests, timings and device readings.")
        workers.forEach { worker ->
            val label = if (workers.size == 1) "Save hardware timeline…" else "Save timeline for worker ${worker.take(8)}…"
            SecondaryAction(label, enabled = !active && !saving && pendingWorker == null, onClick = {
                pendingWorker = worker
                save.launch("trollm-hardware-${worker.take(8)}.jsonl")
            })
        }
    }
    message?.let { Text(it) }
}
