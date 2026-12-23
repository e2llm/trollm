package com.trollm.app

import java.net.URI
import java.util.UUID
import javax.net.ssl.HttpsURLConnection
import org.json.JSONObject

/** Only the selected text and explicit form fields cross this boundary. */
internal class AnswerReport private constructor(
    val excerpt: String,
    val reason: String,
    val note: String,
    val requestId: String,
) {
    val payload: String = JSONObject()
        .put("format", "trollm.answer-report.v1")
        .put("requestId", requestId)
        .put("reason", reason)
        .put("excerpt", excerpt)
        .put("note", note)
        .toString()

    companion object {
        const val MAX_EXCERPT = 1024
        const val MAX_NOTE = 500
        val reasons = listOf("harmful", "misleading", "privacy", "other")

        private fun supported(value: String): Boolean =
            value.toByteArray().toString(Charsets.UTF_8) == value &&
                value.none { (it.isISOControl() && it !in "\n\r\t") || it in '\u202a'..'\u202e' || it in '\u2066'..'\u2069' }

        fun selection(answer: String, from: Int, to: Int): String? {
            if (from !in 0..answer.length || to !in 0..answer.length) return null
            val length = kotlin.math.abs(to - from)
            if (length !in 1..MAX_EXCERPT) return null
            return answer.substring(minOf(from, to), maxOf(from, to)).takeIf { it.isNotBlank() }
        }

        /** Removing private details must never expand the approved passage. */
        fun redacted(original: String, text: String): Boolean {
            if (text.length > original.length || original.length > MAX_EXCERPT) return false
            var cursor = 0
            for (c in text) {
                val found = original.indexOf(c, startIndex = cursor)
                if (found < 0) return false
                cursor = found + 1
            }
            return true
        }

        fun review(selection: String, text: String, reason: String, note: String): AnswerReport? {
            if (text.isBlank() || !redacted(selection, text) || !supported(text) ||
                note.length > MAX_NOTE || !supported(note) || reason !in reasons) return null
            return AnswerReport(text, reason, note, UUID.randomUUID().toString())
        }
    }
}

/** Same request ID and bytes for an explicit retry. Never replay automatically. */
internal class AnswerReportClient(
    private val open: () -> HttpsURLConnection = {
        URI("https://camp.trollm.im/api/reports/v1").toURL().openConnection() as HttpsURLConnection
    },
) {
    fun send(report: AnswerReport): Boolean {
        val data = report.payload.toByteArray(Charsets.UTF_8)
        require(data.size <= 12 * 1024)
        val c = open()
        return try {
            c.requestMethod = "POST"
            c.instanceFollowRedirects = false
            c.useCaches = false
            c.connectTimeout = 10_000
            c.readTimeout = 12_000
            c.doOutput = true
            c.setFixedLengthStreamingMode(data.size)
            c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            c.setRequestProperty("Accept", "application/json")
            c.setRequestProperty("Accept-Encoding", "identity")
            c.setRequestProperty("Cache-Control", "no-store")
            c.outputStream.use { it.write(data) }
            if (c.responseCode !in setOf(200, 201) ||
                c.contentType?.substringBefore(';')?.trim() != "application/json" ||
                c.contentLengthLong > 512) return false
            val response = c.inputStream.use { it.readNBytes(513) }
            if (response.size > 512) return false
            val receipt = JSONObject(response.toString(Charsets.UTF_8))
            receipt.opt("accepted") == true && receipt.opt("requestId") == report.requestId
        } finally {
            c.disconnect()
        }
    }
}
