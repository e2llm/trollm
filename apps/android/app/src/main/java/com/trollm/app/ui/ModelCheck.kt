package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeDisplayLocale
import com.trollm.app.nativeString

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
        title = { Text(nativeString(R.string.check_this_model_on_your_device)) },
        text = {
            Column(
                Modifier.heightIn(max = 360.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(selection.displayLabel)
                Text(nativeString(R.string.value_value_context_tokens, model.engine.displayName, model.ctx))
                Text(nativeString(R.string.value_value_bytes, modelByteSize(model.sizeBytes), model.sizeBytes))
                Text(nativeString(R.string.temperature_value_top_p_value, model.temperature, model.topP))
                SelectionContainer {
                    Text(nativeString(R.string.sha_256_value, model.sha256), style = MaterialTheme.typography.bodySmall)
                }
                Text(nativeString(R.string.runs_seven_short_calls_with_two_synthetic))
                Text(nativeString(R.string.starting_the_check_saves_measurements_on_this_98f04))
                Text(SYSTEM_TRACE_DISCLOSURE)
            }
        },
        confirmButton = { TextButton(enabled = enabled, onClick = onStart) { Text(nativeString(R.string.start_model_check)) } },
        dismissButton = { TextButton(onClick = onDismiss) { Text(nativeString(R.string.back)) } },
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
    return nativeString(R.string.value_value_ms_median_value_value_ms, label, String.format(nativeDisplayLocale(), "%.1f", median.toDouble()), min, max, n, english = "%1\$s %2\$s ms median · %3\$s–%4\$s ms · n=%5\$s")
}

@Composable
internal fun ModelCheckResults(report: JSONObject, summary: JSONObject) {
    val model = report.optJSONArray("models")?.optJSONObject(0)
    val size = summary.measurement("modelSizeBytes")
    val trials = summary.optJSONArray("trials")
    val calls = report.optJSONArray("modelCalls")
    val outcomes = summary.optJSONObject("outcomes")
    SectionHeading(nativeString(R.string.model_check))
    val checkpointState = when (report.optString("workerState")) {
        "paused" -> nativeString(R.string.paused)
        "succeeded" -> nativeString(R.string.completed)
        "failed", "worker-error" -> nativeString(R.string.failed)
        "cancelled" -> nativeString(R.string.cancelled)
        else -> nativeString(R.string.progress_saved)
    }
    Text(nativeString(R.string.saved_worker_checkpoint_value, checkpointState), style = MaterialTheme.typography.bodyMedium)
    if (report.optString("workerState") == "paused") {
        Text(nativeString(R.string.this_checkpoint_covers_the_run_up_to),
            style = MaterialTheme.typography.bodySmall)
    }
    if (model != null) {
        val configured = model.measurement("contextTokens")?.let { nativeString(R.string.value_context_tokens, it) }
        val engine = when (model.optString("engine")) {
            "llamaCpp" -> "llama.cpp"
            "bitnet" -> "BitNet I2_S"
            else -> null
        }
        Text(listOfNotNull(engine?.let { nativeString(R.string.configured_engine_value, it) }, configured?.let { nativeString(R.string.configured_context_value, it) }, size?.let { nativeString(R.string.observed_file_size_value_value_bytes, modelByteSize(it), it) }).joinToString(" · "))
        val sampling = listOf("temperature" to nativeString(R.string.temperature), "topP" to nativeString(R.string.top_p)).mapNotNull { (key, name) ->
            (model.opt(key) as? Number)?.let { "$name $it" }
        }
        if (sampling.isNotEmpty()) {
            Text(nativeString(R.string.configured_sampling_value, sampling.joinToString(" · ")), style = MaterialTheme.typography.bodyMedium)
        }
        SelectionContainer {
            Text("SHA-256 ${model.optString("modelSha256")}", style = MaterialTheme.typography.bodySmall)
        }
    }
    val quality = listOf(
        "exact" to nativeString(R.string.exact), "different" to nativeString(R.string.different), "length" to nativeString(R.string.output_limit),
        "timeout" to nativeString(R.string.timed_out), "error" to nativeString(R.string.errors), "unverified" to nativeString(R.string.unverified), "missing" to nativeString(R.string.missing),
    )
    if (outcomes != null && trials != null) {
        val outcomeText = quality.mapNotNull { (key, label) ->
            outcomes.measurement(key)?.takeIf { key == "exact" || it > 0 }?.let { "$it $label" }
        }.joinToString(" · ")
        Text(nativeString(R.string.exact_answer_check_value_planned_calls, trials.length()))
        Text(outcomeText, style = MaterialTheme.typography.bodyMedium)
    }
    val first = (0 until (trials?.length() ?: 0)).firstNotNullOfOrNull { i ->
        trials?.optJSONObject(i)?.takeIf { it.optString("phase") == "first-worker-call" }
    }
    val firstSeq = first?.measurement("receiptSeq")
    SectionHeading(if (report.optBoolean("resumedWorker")) nativeString(R.string.first_observed_call_in_resumed_worker) else nativeString(R.string.first_observed_call_in_new_run))
    val firstCall = (0 until (calls?.length() ?: 0)).firstNotNullOfOrNull { i ->
        calls?.optJSONObject(i)?.takeIf { firstSeq != null && it.measurement("seq") == firstSeq }
    }
    if (firstCall == null) {
        Text(nativeString(R.string.no_measurements_are_available_for_the_first))
    } else {
        val times = firstCall.optJSONObject("diagnostics")
        val phases = listOfNotNull(
            times?.timing("weightVerifyMs", nativeString(R.string.weight_verification)),
            times?.timing("loadMs", nativeString(R.string.model_load)),
            times?.timing("preparationWaitMs", nativeString(R.string.wait_for_model)),
            firstCall.timing("ms", nativeString(R.string.call)),
            firstCall.optJSONObject("modelIo")?.timing("firstSampledTokenMs", nativeString(R.string.first_sampled_token_from_generation_entry)),
            times?.timing("prefillMs", nativeString(R.string.prefill)),
            times?.timing("generationMs", nativeString(R.string.decode)),
        )
        Text(if (phases.isEmpty()) nativeString(R.string.no_timing_measurements_available) else phases.joinToString(" · "), style = MaterialTheme.typography.bodyMedium)
        val tokenCounts = listOfNotNull(
            firstCall.measurement("tokensIn")?.let { nativeString(R.string.value_input_tokens, it) },
            firstCall.measurement("tokensOut")?.let { nativeString(R.string.value_output_tokens, it) },
        )
        if (tokenCounts.isNotEmpty()) Text(tokenCounts.joinToString(" · "), style = MaterialTheme.typography.bodyMedium)
        val capacity = firstCall.optJSONObject("capacity")
        if (capacity != null) {
            val room = capacity.measurement("contextRemaining")
            val ceiling = capacity.measurement("effectiveMaxTokens")
            if (room != null && ceiling != null) {
                Text(nativeString(R.string.value_context_tokens_available_after_tokenizing_the, room, ceiling),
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
                listOfNotNull(reportedEngine?.let { nativeString(R.string.reported_engine_value, it) }, reportedBackend?.let { nativeString(R.string.reported_backend_value, it) }).joinToString(" · "),
                style = MaterialTheme.typography.bodyMedium,
            )
        }
        val outcome = first?.optString("outcome")
        quality.find { it.first == outcome }?.let { (_, label) ->
            Text(nativeString(R.string.first_call_outcome_value, label), style = MaterialTheme.typography.bodyMedium)
        }
    }
    val loadSeq = summary.measurement("loadReceiptSeq")
    if (loadSeq != null && loadSeq != firstSeq) {
        val laterLoad = (0 until (calls?.length() ?: 0)).firstNotNullOfOrNull { i ->
            calls?.optJSONObject(i)?.takeIf { it.measurement("seq") == loadSeq }
        }?.optJSONObject("diagnostics")
        val loadPhases = listOfNotNull(
            laterLoad?.timing("weightVerifyMs", nativeString(R.string.weight_verification)),
            laterLoad?.timing("loadMs", nativeString(R.string.model_load)),
        )
        if (loadPhases.isNotEmpty()) {
            Text(nativeString(R.string.load_reached_on_a_later_call_value, loadPhases.joinToString(" · ")), style = MaterialTheme.typography.bodyMedium)
        }
    }
    Text(nativeString(R.string.the_operating_system_s_file_cache_may), style = MaterialTheme.typography.bodySmall)
    SectionHeading(nativeString(R.string.calls_using_the_retained_model))
    val retained = summary.optJSONObject("retainedByCase")
    listOf("delivery" to nativeString(R.string.delivery_deadline), "fit" to nativeString(R.string.missing_dimension)).forEach { (key, label) ->
        val stats = retained?.optJSONObject(key)
        Text(nativeString(R.string.value_value_completed, label, stats?.measurement("successfulCalls") ?: 0), style = MaterialTheme.typography.bodyMedium)
        listOfNotNull(
            stats?.timingSpread("callMs", nativeString(R.string.call)),
            stats?.timingSpread("prefillMs", nativeString(R.string.prefill)),
            stats?.timingSpread("decodeMs", nativeString(R.string.decode)),
        ).forEach { Text(it, style = MaterialTheme.typography.bodySmall) }
    }
    val limits = summary.optJSONObject("limits")
    if (limits != null) {
        Text(
            nativeString(R.string.limits_value_output_tokens_per_call_value, limits.optLong("maxOutputTokens"), limits.optLong("callTimeoutS"), limits.optLong("runTimeoutS")),
            style = MaterialTheme.typography.bodySmall,
        )
    }
    Text(nativeString(R.string.this_summary_covers_one_worker_repeat_from), style = MaterialTheme.typography.bodySmall)
}
