package com.trollm.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.trollm.app.ModelCheckSelection
import com.trollm.app.modelByteSize
import java.util.Locale
import org.json.JSONObject

@Composable
internal fun ModelCheckConfirmation(
    selection: ModelCheckSelection,
    enabled: Boolean,
    onDismiss: () -> Unit,
    onStart: () -> Unit,
) {
    val model = selection.model
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Check this model on your device?") },
        text = {
            Column(
                Modifier.heightIn(max = 360.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(selection.label)
                Text("${model.engine.displayName} · ${model.ctx} context tokens")
                Text("${modelByteSize(model.sizeBytes)} · ${model.sizeBytes} bytes")
                Text("Temperature ${model.temperature} · top-p ${model.topP}")
                SelectionContainer {
                    Text("SHA-256 ${model.sha256}", style = MaterialTheme.typography.bodySmall)
                }
                Text("Runs seven short calls with two synthetic cases and the saved file. The check works offline. The run has a five-minute budget. Native setup or cleanup may take longer.")
                Text("Starting the check saves measurements on this device, along with device, build and model information and reply fingerprints. " +
                    "Available readings include app CPU time and memory, system memory, Android thermal status and headroom, " +
                    "and whole-battery temperature, current, voltage, charge or energy counters and charging state. " +
                    "You can preview and save the report from run history.")
                Text(SYSTEM_TRACE_DISCLOSURE)
            }
        },
        confirmButton = { TextButton(enabled = enabled, onClick = onStart) { Text("Start model check") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Back") } },
    )
}

private fun JSONObject.measurement(key: String): Long? =
    (opt(key) as? Number)?.toLong()?.takeIf { it >= 0 }

private fun JSONObject.timing(key: String, label: String): String? =
    measurement(key)?.let { "$label $it ms" }

private fun JSONObject.timingSpread(key: String, label: String): String? {
    val stats = optJSONObject(key) ?: return null
    val n = stats.measurement("n") ?: return null
    val median = stats.opt("median") as? Number ?: return null
    val min = stats.measurement("min") ?: return null
    val max = stats.measurement("max") ?: return null
    return "$label ${String.format(Locale.getDefault(), "%.1f", median.toDouble())} ms median · $min–$max ms · n=$n"
}

@Composable
internal fun ModelCheckResults(report: JSONObject, summary: JSONObject) {
    val model = report.optJSONArray("models")?.optJSONObject(0)
    val size = summary.measurement("modelSizeBytes")
    val trials = summary.optJSONArray("trials")
    val calls = report.optJSONArray("modelCalls")
    val outcomes = summary.optJSONObject("outcomes")
    SectionHeading("Model check")
    val checkpointState = when (report.optString("workerState")) {
        "paused" -> "Paused"
        "succeeded" -> "Completed"
        "failed", "worker-error" -> "Failed"
        "cancelled" -> "Cancelled"
        else -> "Progress saved"
    }
    Text("Saved worker checkpoint · $checkpointState", style = MaterialTheme.typography.bodyMedium)
    if (checkpointState == "Paused") {
        Text("This checkpoint covers the run up to this pause. Later progress may be outside this capture.",
            style = MaterialTheme.typography.bodySmall)
    }
    if (model != null) {
        val configured = model.measurement("contextTokens")?.let { "$it context tokens" }
        val engine = when (model.optString("engine")) {
            "llamaCpp" -> "llama.cpp"
            "bitnet" -> "BitNet I2_S"
            else -> null
        }
        Text(listOfNotNull(engine?.let { "Configured engine · $it" }, configured?.let { "Configured context · $it" }, size?.let { "Observed file size · ${modelByteSize(it)} · $it bytes" }).joinToString(" · "))
        val sampling = listOf("temperature" to "temperature", "topP" to "top-p").mapNotNull { (key, name) ->
            (model.opt(key) as? Number)?.let { "$name $it" }
        }
        if (sampling.isNotEmpty()) {
            Text("Configured sampling · ${sampling.joinToString(" · ")}", style = MaterialTheme.typography.bodyMedium)
        }
        SelectionContainer {
            Text("SHA-256 ${model.optString("modelSha256")}", style = MaterialTheme.typography.bodySmall)
        }
    }
    val quality = listOf(
        "exact" to "exact", "different" to "different", "length" to "output limit",
        "timeout" to "timed out", "error" to "errors", "unverified" to "unverified", "missing" to "missing",
    )
    if (outcomes != null && trials != null) {
        val outcomeText = quality.mapNotNull { (key, label) ->
            outcomes.measurement(key)?.takeIf { key == "exact" || it > 0 }?.let { "$it $label" }
        }.joinToString(" · ")
        Text("Exact-answer check · ${trials.length()} planned calls")
        Text(outcomeText, style = MaterialTheme.typography.bodyMedium)
    }
    val first = (0 until (trials?.length() ?: 0)).firstNotNullOfOrNull { i ->
        trials?.optJSONObject(i)?.takeIf { it.optString("phase") == "first-worker-call" }
    }
    val firstSeq = first?.measurement("receiptSeq")
    SectionHeading(if (report.optBoolean("resumedWorker")) "First observed call in resumed worker" else "First observed call in new run")
    val firstCall = (0 until (calls?.length() ?: 0)).firstNotNullOfOrNull { i ->
        calls?.optJSONObject(i)?.takeIf { firstSeq != null && it.measurement("seq") == firstSeq }
    }
    if (firstCall == null) {
        Text("No measurements are available for the first call.")
    } else {
        val times = firstCall.optJSONObject("diagnostics")
        val phases = listOfNotNull(
            times?.timing("weightVerifyMs", "Weight verification"),
            times?.timing("loadMs", "Model load"),
            times?.timing("preparationWaitMs", "Wait for model"),
            firstCall.timing("ms", "Call"),
            firstCall.optJSONObject("modelIo")?.timing("firstSampledTokenMs", "First sampled token from generation entry"),
            times?.timing("prefillMs", "Prefill"),
            times?.timing("generationMs", "Decode"),
        )
        Text(if (phases.isEmpty()) "No timing measurements available." else phases.joinToString(" · "), style = MaterialTheme.typography.bodyMedium)
        val tokenCounts = listOfNotNull(
            firstCall.measurement("tokensIn")?.let { "$it input tokens" },
            firstCall.measurement("tokensOut")?.let { "$it output tokens" },
        )
        if (tokenCounts.isNotEmpty()) Text(tokenCounts.joinToString(" · "), style = MaterialTheme.typography.bodyMedium)
        val capacity = firstCall.optJSONObject("capacity")
        if (capacity != null) {
            val room = capacity.measurement("contextRemaining")
            val ceiling = capacity.measurement("effectiveMaxTokens")
            if (room != null && ceiling != null) {
                Text("$room context tokens available after tokenizing the prompt · $ceiling effective output token limit",
                    style = MaterialTheme.typography.bodyMedium)
            }
        }
        val reportedSettings = firstCall.optJSONObject("diagnostics")?.optJSONObject("settings")
        val reportedEngine = when (reportedSettings?.optString("engine")) {
            "llama.cpp" -> "llama.cpp"
            "bitnet-i2s" -> "BitNet I2_S"
            else -> null
        }
        val reportedBackend = reportedSettings?.optString("backend")?.takeIf { it == "cpu" }?.let { "CPU" }
        if (reportedEngine != null || reportedBackend != null) {
            Text(
                listOfNotNull(reportedEngine?.let { "Reported engine · $it" }, reportedBackend?.let { "Reported backend · $it" }).joinToString(" · "),
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        val outcome = first?.optString("outcome")
        quality.find { it.first == outcome }?.let { (_, label) ->
            Text("First-call outcome · $label", style = MaterialTheme.typography.bodyMedium)
        }
    }
    val loadSeq = summary.measurement("loadReceiptSeq")
    if (loadSeq != null && loadSeq != firstSeq) {
        val laterLoad = (0 until (calls?.length() ?: 0)).firstNotNullOfOrNull { i ->
            calls?.optJSONObject(i)?.takeIf { it.measurement("seq") == loadSeq }
        }?.optJSONObject("diagnostics")
        val loadPhases = listOfNotNull(
            laterLoad?.timing("weightVerifyMs", "Weight verification"),
            laterLoad?.timing("loadMs", "Model load"),
        )
        if (loadPhases.isNotEmpty()) {
            Text("Load reached on a later call · ${loadPhases.joinToString(" · ")}", style = MaterialTheme.typography.bodyMedium)
        }
    }
    Text("The operating system’s file cache may already be warm.", style = MaterialTheme.typography.bodySmall)
    SectionHeading("Calls using the retained model")
    val retained = summary.optJSONObject("retainedByCase")
    listOf("delivery" to "Delivery deadline", "fit" to "Missing dimension").forEach { (key, label) ->
        val stats = retained?.optJSONObject(key)
        Text("$label · ${stats?.measurement("successfulCalls") ?: 0} completed", style = MaterialTheme.typography.bodyMedium)
        listOfNotNull(
            stats?.timingSpread("callMs", "Call"),
            stats?.timingSpread("prefillMs", "Prefill"),
            stats?.timingSpread("decodeMs", "Decode"),
        ).forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
    }
    val limits = summary.optJSONObject("limits")
    if (limits != null) {
        Text(
            "Limits · ${limits.optLong("maxOutputTokens")} output tokens per call · ${limits.optLong("callTimeoutS")} s per call · ${limits.optLong("runTimeoutS")} s per run",
            style = MaterialTheme.typography.bodySmall,
        )
    }
    Text("This summary covers one worker. Repeat from the model’s setup card to compare runs in history.", style = MaterialTheme.typography.bodySmall)
}
