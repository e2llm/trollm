package com.trollm.app.ui

import androidx.annotation.StringRes
import com.trollm.app.R
import com.trollm.app.nativeString
import org.json.JSONObject
import uniffi.trollm_uniffi.EventLine

/**
 * A bounded technical display line retains only the original fields rendered in
 * the activity log. The complete JSON remains in the authoritative journal.
 * Native labels reformat on locale changes; copying uses the original English
 * technical representation, with its field values and units intact.
 */
internal data class EventDisplay(
    val sequence: ULong,
    private val parts: List<EventPart>,
) {
    fun text(englishOnly: Boolean = false): String = parts.joinToString("") { it.text(englishOnly) }

    fun numbered(englishOnly: Boolean = false): String = "#$sequence ${text(englishOnly)}"
}

internal data class EventPart(
    @StringRes private val label: Int?,
    private val english: String,
    private val values: List<Any?> = emptyList(),
) {
    fun text(englishOnly: Boolean): String {
        val id = label ?: return english
        val arguments = values.map { value ->
            if (value is EventPart) value.text(englishOnly) else value
        }
        return nativeString(id, *arguments.toTypedArray(), english = english, englishOnly = englishOnly)
    }
}

fun renderEvent(event: EventLine): String = eventDisplay(event).text()

internal fun eventDisplay(event: EventLine): EventDisplay =
    eventDisplay(event.eventType, event.seq, event.json)

internal fun renderEventJson(eventType: String, seq: ULong, json: String): String =
    eventDisplay(eventType, seq, json).text()

/** Render only the closed set of event types and original structured fields. */
private fun eventDisplay(eventType: String, seq: ULong, json: String): EventDisplay {
    val fields = runCatching { JSONObject(json) }.getOrNull()
    fun str(key: String) = fields?.optString(key)?.takeIf { it.isNotEmpty() }
    // JSONObject.optLong coerces strings and truncates fractions. Only recorded,
    // exact nonnegative integers in range are measurements we can display.
    fun num(key: String): Long? {
        val value = fields?.opt(key) as? Number ?: return null
        val decimal = value.toString().toBigDecimalOrNull() ?: return null
        return runCatching { decimal.longValueExact() }.getOrNull()?.takeIf { it >= 0 }
    }
    fun literal(value: String) = EventPart(null, value)
    fun message(@StringRes id: Int, vararg args: Any?, english: String) = EventPart(id, english, args.toList())
    fun measured(key: String): Any = num(key)?.toString() ?: message(R.string.unknown_b23a6, english = "unknown")
    val finishReason = (fields?.opt("finishReason") as? String)?.takeIf { it.isNotBlank() }
    val parts = when (eventType) {
        "run_started" -> listOf(message(R.string.run_started_plan_value, str("plan") ?: "?", english = "Run started — plan %1\$s"))
        "plan_loaded" -> listOf(message(R.string.plan_loaded_value, str("plan") ?: "?", english = "Plan loaded: %1\$s"))
        "node_entered" -> listOf(literal("→ ${str("node") ?: "?"}"))
        "node_exited" -> if (str("phase") == "attempt") {
            listOf(message(R.string.timing_recorded_value, str("node") ?: "?", english = "Timing recorded: %1\$s"))
        } else listOf(literal("← ${str("node") ?: "?"}"))
        "model_call" -> listOfNotNull(
            message(R.string.model_value, str("slot") ?: "?", english = "model[%1\$s] "),
            message(R.string.value_value_tokens_value_ms, measured("tokensIn"), measured("tokensOut"), measured("ms"), english = "%1\$s→%2\$s tokens, %3\$s ms"),
            finishReason?.let { message(R.string.finish_value, it, english = "; finish %1\$s") },
        )
        "tool_call_prepared" -> listOf(message(R.string.tool_arguments_prepared, english = "Tool arguments prepared"))
        "tool_call_outcome_acknowledged" -> listOf(message(R.string.outcome_report_acknowledged, english = "Outcome report acknowledged"))
        "tool_call_intent" -> listOf(message(R.string.tool_intent_value_value, str("server"), str("tool"), english = "tool intent: %1\$s.%2\$s"))
        "tool_call_result" -> listOfNotNull(
            message(R.string.tool_result_value_value, str("server"), str("tool"), english = "tool result: %1\$s.%2\$s"),
            str("provenance")?.let { literal(" ($it)") },
        )
        "cache_hit" -> listOf(message(R.string.cache_hit_value_value, str("server"), str("tool"), english = "cache hit: %1\$s.%2\$s"))
        "served_from_file" -> listOf(message(R.string.served_from_file_value_value, str("server"), str("tool"), english = "served from file: %1\$s.%2\$s"))
        "artifact_written" -> listOf(message(R.string.artifact_written_value_bytes, measured("bytes"), english = "artifact written (%1\$s bytes)"))
        "fetch_progress" -> listOf(message(R.string.fetching_pages_value_pages_value_items, num("pages") ?: "?", num("items") ?: "?", english = "fetching pages… %1\$s pages, %2\$s items"))
        "transition" -> listOf(literal("${str("from")} —[${str("key")}]→ ${str("to")}"))
        "budget_exhausted" -> listOf(message(R.string.budget_exhausted_value, str("budget"), english = "budget exhausted: %1\$s"))
        "paused" -> listOf(message(R.string.paused_value_8628e, str("reason") ?: "", english = "paused: %1\$s"))
        "resumed" -> listOf(message(R.string.resumed, english = "resumed"))
        "error" -> listOf(message(R.string.error_value_value, str("class") ?: "?", str("detail") ?: "", english = "error[%1\$s]: %2\$s"))
        "run_ended" -> listOf(message(R.string.run_ended_value, str("outcome") ?: "?", english = "run ended: %1\$s"))
        else -> listOf(literal("$eventType (#$seq)"))
    }
    return EventDisplay(seq, parts)
}
