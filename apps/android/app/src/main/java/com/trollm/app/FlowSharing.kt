package com.trollm.app

import org.json.JSONArray
import org.json.JSONObject

enum class ShareInterpretation(val wireName: String) {
    TEXT("text"), URL("url"), ATTACHMENT("attachment"),
}

data class ShareReceive(
    val mimeTypes: List<String>,
    val interpretation: ShareInterpretation,
    val input: String,
    val maxItems: Int,
    val maxBytes: Long,
) {
    fun accepts(mime: String): Boolean = mimeTypes.any { ShareMime.matches(it, mime) }

    fun acceptsAttachment(mime: String): Boolean =
        interpretation == ShareInterpretation.ATTACHMENT && accepts(mime) &&
            ("*/*" in mimeTypes || ShareMime.inspectedAttachment(mime))

    fun textValue(mime: String, value: String, fields: List<StructuredInputField>): String? {
        if (interpretation == ShareInterpretation.ATTACHMENT || !accepts(mime)) return null
        if (value.isBlank() || value.toByteArray(Charsets.UTF_8).size > maxBytes) return null
        val admitted = if (interpretation == ShareInterpretation.URL) {
            val address = if (mime == "text/uri-list") {
                value.lineSequence().map(String::trim).filter { it.isNotEmpty() && !it.startsWith("#") }
                    .take(2).toList().singleOrNull()
            } else value.trim()
            address?.takeIf(StructuredInput::validUrl) ?: return null
        } else value
        val field = fields.firstOrNull { it.key == input }
        if (field != null && admitted.trim().let { it.codePointCount(0, it.length) } > field.maxLength) return null
        return admitted
    }
}

data class ShareSend(val artifact: String?, val mimeType: String)

data class FlowSharing(val receive: List<ShareReceive>, val send: List<ShareSend>) {
    companion object {
        internal const val MAX_TEXT_BYTES = 48 * 1024L
        internal const val MAX_FILE_BYTES = 8 * 1024 * 1024L
        internal const val MAX_FILE_ITEMS = 8
        private val artifactName = Regex("[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
        private val internalArtifacts = setOf("calculation", "price-extraction", "unique-selection",
            "equality-proof", "prepared-worklist", "collection-total", "filtered-records",
            "matched-record", "ordered-records")

        internal fun parse(root: JSONObject, fields: List<StructuredInputField>): FlowSharing? {
            if (!root.has("sharing")) {
                require(fields.none { it.kind == "attachment" }) { "Attachment input requires a share declaration." }
                return null
            }
            require(root.getString("format") == "trollm.flow-setup.v2")
            val value = root.getJSONObject("sharing")
            require(value.keys().asSequence().all { it in setOf("version", "receive", "send") })
            require(integer(value, "version") == 1L)
            val patterns = mutableListOf<Pair<String, Boolean>>()
            val receive = declarations(value, "receive").map { item ->
                require(item.keys().asSequence().toSet() == setOf("mimeTypes", "as", "input", "maxItems", "maxBytes"))
                val mime = item.getJSONArray("mimeTypes")
                require(mime.length() in 1..8)
                val types = (0 until mime.length()).map { mime.get(it) as String }
                val interpretation = ShareInterpretation.entries.single { it.wireName == item.get("as") }
                val input = item.get("input") as String
                val count = integer(item, "maxItems")
                val size = integer(item, "maxBytes")
                val field = fields.firstOrNull { it.key == input }
                when (interpretation) {
                    ShareInterpretation.TEXT -> require(
                        ((input == "\$text" && fields.isEmpty()) || field?.kind == "text") &&
                            count == 1L && size in 1..MAX_TEXT_BYTES && types.all { it == "text/plain" },
                    )
                    ShareInterpretation.URL -> require(field?.kind == "url" && count == 1L &&
                        size in 1..MAX_TEXT_BYTES && types.all { it == "text/plain" || it == "text/uri-list" })
                    ShareInterpretation.ATTACHMENT -> require(field?.kind == "attachment" && field.maxLength >= 64 &&
                        count in 1..MAX_FILE_ITEMS.toLong() && size in 1..MAX_FILE_BYTES &&
                        types.all(ShareMime::attachmentPattern))
                }
                val files = interpretation == ShareInterpretation.ATTACHMENT
                types.forEach { type ->
                    require(patterns.none { (pattern, isFile) ->
                        files == isFile && (ShareMime.matches(pattern, type) || ShareMime.matches(type, pattern))
                    }) { "Share input MIME declarations overlap." }
                    patterns += type to files
                }
                ShareReceive(types, interpretation, input, count.toInt(), size)
            }
            val attachmentFields = fields.filter { it.kind == "attachment" }
            require(attachmentFields.size <= 1 && attachmentFields.all { field ->
                receive.any { it.input == field.key && it.interpretation == ShareInterpretation.ATTACHMENT }
            })
            val outputs = mutableSetOf<String?>()
            val send = declarations(value, "send").map { item ->
                val mime = item.get("mimeType") as String
                val artifact = when (item.get("source")) {
                    "report" -> {
                        require(item.keys().asSequence().toSet() == setOf("source", "mimeType") && mime == "text/plain")
                        null
                    }
                    "artifact" -> {
                        require(item.keys().asSequence().toSet() == setOf("source", "mimeType", "artifact"))
                        val name = item.get("artifact") as String
                        require(artifactName.matches(name) && name !in internalArtifacts &&
                            !name.startsWith("model-failure-") && (mime == "application/json" ||
                                (name == "shared-original" && ShareMime.concrete(mime))))
                        name
                    }
                    else -> error("Unknown share output source.")
                }
                require(outputs.add(artifact))
                ShareSend(artifact, mime)
            }
            require(receive.isNotEmpty() || send.isNotEmpty())
            return FlowSharing(receive, send)
        }

        private fun declarations(value: JSONObject, name: String): List<JSONObject> {
            if (!value.has(name)) return emptyList()
            val entries: JSONArray = value.getJSONArray(name)
            require(entries.length() <= 8)
            return (0 until entries.length()).map(entries::getJSONObject)
        }

        private fun integer(value: JSONObject, key: String): Long = when (val item = value.get(key)) {
            is Int -> item.toLong()
            is Long -> item
            else -> error("Share limits require whole numbers.")
        }
    }
}

internal object ShareMime {
    private val concreteMime = Regex("[a-z0-9!#$&^_.+\\-]+/[a-z0-9!#$&^_.+\\-]+")
    fun concrete(value: String): Boolean = value.length <= 127 && concreteMime.matches(value)

    fun transportPattern(value: String): Boolean = concrete(value) || value == "*/*" ||
        (value.endsWith("/*") && concrete(value.substringBefore('/') + "/valid"))

    private val inspectedAttachments = setOf(
        "application/pdf", "image/jpeg", "image/png", "image/gif",
        "image/webp", "image/bmp", "image/tiff", "audio/wav",
        "audio/wave", "audio/x-wav", "audio/ogg", "audio/opus",
        "audio/flac", "audio/x-flac", "audio/mpeg", "audio/mp4",
        "audio/x-m4a", "audio/amr",
    )

    fun inspectedAttachment(mime: String): Boolean = mime in inspectedAttachments

    fun attachmentPattern(value: String): Boolean =
        value in setOf("*/*", "image/*", "audio/*") || inspectedAttachment(value)

    fun matches(pattern: String, actual: String): Boolean =
        pattern == actual || pattern == "*/*" ||
            (pattern.endsWith("/*") && pattern.substringBefore('/') == actual.substringBefore('/'))
}

internal data class ShareDraft(
    val input: String, val value: String, val filesId: String? = null, val installation: String? = null,
) {
    fun save(): String = JSONObject().put("input", input).put("value", value)
        .put("filesId", filesId).put("installation", installation).toString()

    companion object {
        fun restore(value: String): ShareDraft {
            val item = JSONObject(value)
            return ShareDraft(item.getString("input"), item.getString("value"),
                item.opt("filesId") as? String, item.opt("installation") as? String)
        }
    }
}
