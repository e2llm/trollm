package com.trollm.app

import java.net.URI
import org.json.JSONObject

fun FlowSetup.modelDisplayLabel(slot: String, defaults: FlowSetup, localize: Boolean = false): String =
    if (models.getValue(slot).sha256 != defaults.models.getValue(slot).sha256) {
        nativeString(R.string.review_custom_model, slot, english = "%1\$s (custom model)", englishOnly = !localize)
    } else defaults.models.getValue(slot).label

/** Safe, human-readable comparison of the reviewed bundle and saved model setup. */
internal data class ModelSettingChange(val label: String, val reviewed: String, val effective: String)

internal data class ReviewedModelChange(
    val slot: String,
    val reviewedLabel: String,
    val effectiveLabel: String,
    val reviewedSha256: String,
    val effectiveSha256: String,
    val source: String,
    val changes: List<ModelSettingChange>,
)

private fun modelSourceLabel(model: ModelRequirement): String {
    if (model.requiresLocalFile) return nativeString(R.string.review_local_gguf_file, english = "Local GGUF file")
    // URLs may carry credentials in paths or query parameters. Show only
    // the validated scheme, hostname and port, never the complete URL.
    val uri = URI(model.url)
    val host = uri.host ?: return nativeString(R.string.https_model_source, english = "HTTPS model source")
    val port = if (uri.port != -1 && uri.port != 443) ":${uri.port}" else ""
    return "https://$host$port"
}

internal fun reviewedModelChanges(pinned: FlowSetup, effective: FlowSetup): List<ReviewedModelChange> =
    pinned.models.mapNotNull { (slot, reviewed) ->
        val model = effective.models.getValue(slot)
        if (reviewed == model) return@mapNotNull null
        val changes = buildList {
            if (reviewed.url != model.url) {
                val before = modelSourceLabel(reviewed)
                val after = modelSourceLabel(model)
                add(ModelSettingChange(nativeString(R.string.model_source, english = "Model source"), before,
                    if (before == after) nativeString(R.string.value_url_changed, after, english = "%1\$s (URL changed)") else after))
            }
            if (reviewed.sizeBytes != model.sizeBytes) add(ModelSettingChange(
                nativeString(R.string.file_size, english = "File size"), nativeString(R.string.value_bytes, reviewed.sizeBytes, english = "%1\$s bytes"), nativeString(R.string.value_bytes, model.sizeBytes, english = "%1\$s bytes"),
            ))
            if (reviewed.engine != model.engine) add(ModelSettingChange(
                nativeString(R.string.review_model_engine, english = "Engine"), reviewed.engine.displayName, model.engine.displayName,
            ))
            if (reviewed.ctx != model.ctx) add(ModelSettingChange(
                nativeString(R.string.context_window_tokens, english = "Context window (tokens)"), reviewed.ctx.toString(), model.ctx.toString(),
            ))
            if (reviewed.temperature != model.temperature) add(ModelSettingChange(
                nativeString(R.string.temperature, english = "Temperature"), reviewed.temperature.toString(), model.temperature.toString(),
            ))
            if (reviewed.topP != model.topP) add(ModelSettingChange(
                nativeString(R.string.top_p, english = "Top P"), reviewed.topP.toString(), model.topP.toString(),
            ))
        }
        ReviewedModelChange(
            slot, reviewed.label, effective.modelDisplayLabel(slot, pinned, localize = true),
            reviewed.sha256, model.sha256, modelSourceLabel(model), changes,
        )
    }

/** A review authorizes only the exact displayed effective model settings for
 * this setup. Owners can instead restore their manifest defaults. */
internal fun reviewedModelsAccepted(
    personalReviewRequired: Boolean,
    pinned: FlowSetup,
    effective: FlowSetup?,
    acknowledged: Map<String, ModelRequirement>?,
): Boolean = effective != null &&
    (!personalReviewRequired || effective.models == pinned.models || effective.models == acknowledged)

/** Only explicit differences from the pinned descriptor are persisted. */
data class ModelOverride(
    val url: String,
    val sha256: String,
    val sizeBytes: Long,
    val ctx: Int,
    val temperature: Double,
    val topP: Double,
) {
    fun applyTo(default: ModelRequirement): ModelRequirement = default.copy(
        url = url, sha256 = sha256, sizeBytes = sizeBytes, ctx = ctx,
        temperature = temperature, topP = topP,
    ).also { it.validate() }
}

data class FlowSetupOverrides(
    val models: Map<String, ModelOverride> = emptyMap(),
    val connections: Map<String, String> = emptyMap(),
) {
    fun applyTo(defaults: FlowSetup): FlowSetup {
        requireNative(models.keys.all { it in defaults.models } && connections.keys.all { it in defaults.connections },
            R.string.saved_settings_refer_to_a_model_or,
            english = "Saved settings refer to a model or connection no longer declared by this flow. Restore defaults.")
        return defaults.copy(
            models = defaults.models.mapValues { (slot, model) -> models[slot]?.applyTo(model) ?: model },
            connections = defaults.connections.mapValues { (name, connection) ->
                val override = connections[name] ?: return@mapValues connection
                if (connection.isAnonymous) {
                    requireNative(ConnectionInput.canonicalEndpoint(override) == ConnectionInput.canonicalEndpoint(connection.url),
                        R.string.use_the_endpoint_declared_by_this_flow, name,
                        english = "Use the endpoint declared by this flow for %1\$s. Restore defaults.")
                    connection
                } else {
                    connection.copy(url = override.also(::validateSetupUrl))
                }
            },
        )
    }

    fun toJson(): String {
        val modelJson = JSONObject()
        models.forEach { (slot, model) -> modelJson.put(slot, JSONObject()
            .put("url", model.url).put("sha256", model.sha256).put("sizeBytes", model.sizeBytes)
            .put("ctx", model.ctx).put("temperature", model.temperature).put("topP", model.topP)) }
        val connectionJson = JSONObject()
        connections.forEach { (name, url) -> connectionJson.put(name, JSONObject().put("url", url)) }
        return JSONObject().put("version", 1).put("models", modelJson).put("connections", connectionJson).toString()
    }

    companion object {
        fun parse(json: String, defaults: FlowSetup): FlowSetupOverrides {
            val root = JSONObject(json)
            root.onlyKeys(setOf("version", "models", "connections"))
            require(root.integer("version") == 1L) { "Unsupported advanced settings version." }
            val models = linkedMapOf<String, ModelOverride>()
            root.getJSONObject("models").let { entries ->
                entries.keys().forEach { slot ->
                    requireSafeSetupKey(slot)
                    val item = entries.getJSONObject(slot)
                    item.onlyKeys(setOf("url", "sha256", "sizeBytes", "ctx", "temperature", "topP"))
                    val ctx = item.integer("ctx")
                    require(ctx in 1..Int.MAX_VALUE.toLong()) { "Context must be a positive integer." }
                    models[slot] = ModelOverride(item.string("url"), item.string("sha256"),
                        item.integer("sizeBytes"), ctx.toInt(), item.number("temperature"), item.number("topP"))
                }
            }
            val connections = linkedMapOf<String, String>()
            root.getJSONObject("connections").let { entries ->
                entries.keys().forEach { name ->
                    requireSafeSetupKey(name)
                    val item = entries.getJSONObject(name)
                    item.onlyKeys(setOf("url"))
                    connections[name] = item.string("url")
                }
            }
            return FlowSetupOverrides(models, connections).also { it.applyTo(defaults) }
        }

        fun between(defaults: FlowSetup, effective: FlowSetup): FlowSetupOverrides {
            require(defaults.models.keys == effective.models.keys && defaults.connections.keys == effective.connections.keys) {
                "Advanced settings must keep the flow's declared models and connections."
            }
            val models = effective.models.filter { (slot, model) -> model != defaults.models.getValue(slot) }
                .mapValues { (_, model) -> ModelOverride(model.url, model.sha256, model.sizeBytes, model.ctx, model.temperature, model.topP) }
            val connections = effective.connections.filter { (name, connection) -> connection.url != defaults.connections.getValue(name).url }
                .mapValues { (_, connection) -> connection.url }
            return FlowSetupOverrides(models, connections).also { it.applyTo(defaults) }
        }
    }
}

private fun JSONObject.onlyKeys(allowed: Set<String>) {
    require(keys().asSequence().all { it in allowed }) { "Advanced settings contain unsupported fields. Restore defaults." }
}

private fun JSONObject.string(name: String): String = (get(name) as? String)
    ?: throw IllegalArgumentException("Advanced settings contain an invalid text field.")

private fun JSONObject.integer(name: String): Long {
    val value = get(name)
    require(value is Int || value is Long) { "Advanced settings require whole-number size and context values." }
    return (value as Number).toLong()
}

private fun JSONObject.number(name: String): Double = (get(name) as? Number)?.toDouble()
    ?: throw IllegalArgumentException("Advanced settings contain an invalid sampling value.")

/** String persistence is injectable so the real codec/overlay can be tested on JVM. */
class FlowSetupOverrideStore(
    private val read: (String) -> String?,
    private val write: (String, String?) -> Boolean,
) {
    private fun key(flowSha: String): String {
        require(Regex("[a-f0-9]{64}").matches(flowSha)) { "Invalid pinned flow identity." }
        return flowSha
    }

    fun load(flowSha: String, defaults: FlowSetup): FlowSetup =
        read(key(flowSha))?.let { FlowSetupOverrides.parse(it, defaults).applyTo(defaults) } ?: defaults

    fun save(flowSha: String, defaults: FlowSetup, effective: FlowSetup) {
        val overrides = FlowSetupOverrides.between(defaults, effective)
        check(write(key(flowSha), overrides.toJson())) { nativeString(R.string.could_not_save_advanced_settings, english = "Could not save advanced settings.") }
    }

    fun restore(flowSha: String) {
        check(write(key(flowSha), null)) { nativeString(R.string.could_not_restore_default_settings, english = "Could not restore default settings.") }
    }
}
