package com.trollm.app

import java.util.Base64
import org.json.JSONObject

internal const val MAX_EDITOR_ARCHIVE_BYTES = 2 * 1024 * 1024
private const val MAX_BASE64 = ((MAX_EDITOR_ARCHIVE_BYTES + 2) / 3) * 4
private val digest = Regex("[a-f0-9]{64}")

internal sealed interface EditorAction {
    data class DraftState(val state: String) : EditorAction
    data class Review(val bytes: ByteArray, val baseInstallation: String?) : EditorAction
    data class Export(val bytes: ByteArray) : EditorAction
    data object OpenInstalled : EditorAction
}

internal data class EditorMessage(val id: Long, val action: EditorAction)

/** Only the native-created message port can deliver requests. This parser additionally
 * fences each message to that view's session, ordered IDs, a bounded archive and one operation. */
internal class EditorMessages(private val session: String) {
    private var lastId = 0L

    fun parse(text: String): EditorMessage {
        require(text.length <= MAX_BASE64 + 2048)
        val request = JSONObject(text)
        require(request.getString("session") == session)
        val id = request.getLong("id")
        require(id > lastId && id <= 1_000_000L)
        val common = setOf("session", "id", "operation")
        val operation = request.getString("operation")
        val fields = when (operation) {
            "draftState" -> setOf("state")
            "review" -> setOf("archive", "baseInstallation")
            "export" -> setOf("archive")
            "openInstalled" -> emptySet()
            else -> error("Unknown editor operation")
        }
        require(request.keys().asSequence().all { it in common || it in fields })
        val action = when (operation) {
            "draftState" -> EditorAction.DraftState(request.getString("state").also {
                require(it in setOf("clean", "pending", "saved", "failed"))
            })
            "review" -> EditorAction.Review(archive(request), request.optString("baseInstallation").ifEmpty { null }?.also {
                require(digest.matches(it))
            })
            "export" -> EditorAction.Export(archive(request))
            else -> EditorAction.OpenInstalled
        }
        lastId = id
        return EditorMessage(id, action)
    }

    // A configuration event never consumes a request ID or carries a reply.
    fun language(tag: String): JSONObject =
        JSONObject().put("session", session).put("event", "language").put("language", tag)

    /** Resolve app-owned copy at dispatch, including a locale change while
     * the picker was open. Keep protocol fields and diagnostic text intact. */
    fun reply(id: Long, ok: Boolean, error: NativeMessage?, result: JSONObject?): JSONObject =
        JSONObject().put("session", session).put("id", id).put("ok", ok).apply {
            error?.let { put("error", it.text()) }
            result?.let { put("result", it) }
        }

    private fun archive(request: JSONObject): ByteArray {
        val encoded = request.getString("archive")
        require(encoded.length in 1..MAX_BASE64)
        val decoded = Base64.getDecoder().decode(encoded)
        require(decoded.size in 1..MAX_EDITOR_ARCHIVE_BYTES && Base64.getEncoder().encodeToString(decoded) == encoded)
        return decoded
    }
}
