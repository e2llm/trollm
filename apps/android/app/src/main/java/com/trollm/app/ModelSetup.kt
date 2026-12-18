package com.trollm.app

import java.net.URI
import org.json.JSONObject

class ModelPreparationException(message: String) : IllegalStateException(message)

internal const val BITNET_SHA256 = "4221b252fdd5fd25e15847adfeb5ee88886506ba50b8a34548374492884c2162"
internal const val BITNET_BYTES = 1_187_801_280L

/** A downgraded app leaves an owned pilot transfer available to its capable build. */
internal fun canVerifyModelFile(hash: String, bitnetIncluded: Boolean): Boolean =
    bitnetIncluded || hash != BITNET_SHA256

internal inline fun transferBlocksNewDownload(hash: String, bitnetIncluded: Boolean, stillActive: () -> Boolean): Boolean =
    canVerifyModelFile(hash, bitnetIncluded) || stillActive()

enum class ModelEngine(val wireValue: String, val displayName: String) {
    LLAMA_CPP("llamaCpp", "llama.cpp"),
    BITNET("bitnet", "BitNet (prose reasoning only)");

    fun unavailableReason(bitnetIncluded: Boolean): String? =
        if (this == BITNET && !bitnetIncluded) "This flow requires a build with the BitNet I2_S engine." else null

    companion object {
        fun parse(value: String): ModelEngine = entries.firstOrNull { it.wireValue == value }
            ?: throw IllegalArgumentException("Unsupported model engine.")
    }
}

/** Setup defaults are separate from the v1 execution graph. */
data class ModelRequirement(
    val label: String,
    val url: String,
    val sha256: String,
    val sizeBytes: Long,
    val ctx: Int,
    val temperature: Double = 0.2,
    val topP: Double = 0.95,
    val engine: ModelEngine = ModelEngine.LLAMA_CPP,
) {
    val requiresLocalFile: Boolean get() = url == "urn:sha256:$sha256"

    fun validate() {
        require(label.isNotBlank()) { "Model label is missing." }
        require(Regex("[a-f0-9]{64}").matches(sha256)) { "Invalid model SHA256." }
        require(sizeBytes > 0 && ctx > 0) { "Invalid model size or context." }
        require(temperature.isFinite() && temperature in 0.0..2.0 && topP.isFinite() && topP > 0 && topP <= 1) { "Invalid sampling settings." }
        if (engine == ModelEngine.BITNET) {
            require(sha256 == BITNET_SHA256 && sizeBytes == BITNET_BYTES && ctx <= 4096) {
                "BitNet requires the official 2B4T I2_S model and a context of up to 4096 tokens."
            }
        } else {
            require(sha256 != BITNET_SHA256) { "The official 2B4T I2_S model requires the BitNet engine." }
        }
        if (url.startsWith("urn:")) {
            require(requiresLocalFile) { "An offline model URN must match its exact SHA-256." }
        } else {
            validateSetupUrl(url)
        }
    }
}

data class ConnectionRequirement(val url: String, val auth: String, val issuerUrl: String?) {
    val isAnonymous: Boolean get() = auth == "anonymous"
}

data class FlowSetup(
    val title: String,
    val description: String?,
    val inputLabel: String?,
    val inputPlaceholder: String?,
    val models: Map<String, ModelRequirement>,
    val connections: Map<String, ConnectionRequirement>,
    val inputFields: List<StructuredInputField> = emptyList(),
    val diagnosticCapture: String? = null,
    val sharing: FlowSharing? = null,
) {
    fun requiredSignInConnections(remoteAllowed: Boolean): Map<String, ConnectionRequirement> =
        if (remoteAllowed) signInConnections else emptyMap()

    val signInConnections: Map<String, ConnectionRequirement> get() = connections.filterValues { !it.isAnonymous }

    fun unavailableModelEngineReason(bitnetIncluded: Boolean): String? =
        models.values.firstNotNullOfOrNull { it.engine.unavailableReason(bitnetIncluded) }

    internal inline fun <T> inspectModelStorage(bitnetIncluded: Boolean, inspect: () -> T): T {
        unavailableModelEngineReason(bitnetIncluded)?.let { throw ModelPreparationException(it) }
        return inspect()
    }

    fun configuration(paths: Map<String, String>): String {
        require(paths.keys == models.keys && paths.values.all { it.isNotBlank() }) { "Models are not ready." }
        val configured = JSONObject()
        models.forEach { (slot, model) ->
            val item = JSONObject().put("path", paths.getValue(slot))
                .put("sha256", model.sha256).put("ctx", model.ctx)
                .put("temperature", model.temperature).put("topP", model.topP)
            if (model.engine != ModelEngine.LLAMA_CPP) item.put("engine", model.engine.wireValue)
            configured.put(slot, item)
        }
        val servers = JSONObject()
        connections.forEach { (name, connection) -> servers.put(name, JSONObject().put("url", connection.url)) }
        return JSONObject().put("version", 1).put("models", configured).put("connections", servers).toString()
    }

    companion object {
        fun parse(json: String): FlowSetup {
            val root = JSONObject(json)
            require(root.getString("format") in setOf("trollm.flow-setup.v1", "trollm.flow-setup.v2")) { "Unsupported setup format." }
            val models = linkedMapOf<String, ModelRequirement>()
            val entries = root.getJSONObject("models")
            entries.keys().forEach { slot ->
                requireSafeSetupKey(slot)
                val item = entries.getJSONObject(slot)
                models[slot] = ModelRequirement(item.getString("label"), item.getString("url"),
                    item.getString("sha256"), item.getLong("sizeBytes"), item.getInt("ctx"),
                    item.optDouble("temperature", 0.2), item.optDouble("topP", 0.95),
                    if (item.has("engine")) ModelEngine.parse(item.getString("engine")) else ModelEngine.LLAMA_CPP).also { it.validate() }
            }
            val connections = linkedMapOf<String, ConnectionRequirement>()
            root.optJSONObject("connections")?.let { servers ->
                servers.keys().forEach { name ->
                    requireSafeSetupKey(name)
                    val item = servers.getJSONObject(name)
                    val url = item.getString("url").also(::validateSetupUrl)
                    val auth = item.getString("auth")
                    require(auth in setOf("anonymous", "bearer", "oauth")) { "Unsupported connection authentication." }
                    val issuer = if (auth == "anonymous") {
                        require(item.isNull("issuerUrl")) { "An anonymous connection cannot declare an OAuth issuer." }
                        ConnectionInput.canonicalEndpoint(url)
                        null
                    } else {
                        item.optString("issuerUrl").takeIf { it.isNotBlank() }?.also(::validateSetupUrl)
                    }
                    connections[name] = ConnectionRequirement(url, auth, issuer)
                }
            }
            val title = root.getString("title")
            require(title.isNotBlank()) { "Setup title is missing." }
            val input = root.optJSONObject("input")
            val fields = StructuredInput.fields(input)
            return FlowSetup(title, root.optString("description").takeIf { it.isNotBlank() },
                input?.optString("label")?.takeIf { it.isNotBlank() },
                input?.takeUnless { it.isNull("placeholder") }?.optString("placeholder")?.takeIf { it.isNotBlank() }, models, connections,
                fields, root.opt("diagnosticCapture") as? String, FlowSharing.parse(root, fields))
        }
    }
}

internal fun requireSafeSetupKey(value: String) {
    require(Regex("[A-Za-z0-9][A-Za-z0-9_-]*").matches(value)) { "Invalid setup slot or connection name." }
}

internal fun validateSetupUrl(value: String) {
    val uri = URI(value)
    require(uri.scheme == "https" && !uri.host.isNullOrBlank() && uri.rawUserInfo == null && uri.rawFragment == null) { "Use an HTTPS URL without embedded credentials or a fragment." }
}
