package com.trollm.app

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.net.URL
import java.security.cert.Certificate
import javax.net.ssl.HttpsURLConnection
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class AnswerReportTest {
    @Test fun onlyExplicitExcerptIsIncluded() {
        val text = "private context\nexample sensitive result\nprivate ending"
        val from = text.indexOf("example")
        val to = text.lastIndexOf('\n')
        val selected = checkNotNull(AnswerReport.selection(text, to, from))
        assertEquals("example sensitive result", selected)
        val report = checkNotNull(AnswerReport.review(selected, "example result", "privacy", "See this"))
        val json = JSONObject(report.payload)
        assertEquals(setOf("format", "requestId", "excerpt", "reason", "note"), json.keys().asSequence().toSet())
        assertEquals("trollm.answer-report.v1", json.getString("format"))
        assertEquals("example result", json.getString("excerpt"))
        assertEquals("privacy", json.getString("reason"))
        assertEquals("See this", json.getString("note"))
        assertFalse(report.payload.contains("private"))
        assertFalse(report.payload.contains("sensitive"))
        assertFalse(report.toString().contains("example result"))
    }

    @Test fun rejectMissingOversizedInjectedAndInvisibleContent() {
        assertNull(AnswerReport.selection("old", -1, 0))
        assertNull(AnswerReport.selection("old", 0, 4))
        assertNull(AnswerReport.selection("old", 0, 0))
        assertNull(AnswerReport.selection("   ", 0, 2))
        assertNull(AnswerReport.selection("x".repeat(1025), 0, 1025))
        assertNull(AnswerReport.review("answer", "", "other", ""))
        assertNull(AnswerReport.review("answer", "new input", "other", ""))
        assertNull(AnswerReport.review("test", "test", "other", "n".repeat(501)))
        assertNull(AnswerReport.review("test", "test", "raw prompt", ""))
        for (bad in listOf("A\u202eZ", "A\u0000Z", "\ud83c")) {
            assertNull(AnswerReport.review(bad, bad, "other", ""))
        }
        assertNotNull(AnswerReport.review("日本語 العَرَبِيَّة 🧩", "日本語 🧩", "misleading", ""))
    }

    @Test fun sendingIsExplicitAndRetriesReuseTheReviewedBytes() {
        val report = checkNotNull(AnswerReport.review("excerpt", "excerpt", "harmful", "note"))
        val attempts = mutableListOf<TestConnection>()
        val client = AnswerReportClient {
            TestConnection(if (attempts.isEmpty()) 503 else 201, report.requestId).also { attempts.add(it) }
        }
        assertTrue(attempts.isEmpty())
        assertFalse(client.send(report))
        assertEquals(1, attempts.size)
        assertTrue(client.send(report))
        assertEquals(2, attempts.size)
        attempts.forEach {
            assertEquals(report.payload, it.sent.toString("UTF-8"))
            assertFalse(it.instanceFollowRedirects)
            assertFalse(it.useCaches)
            assertEquals("POST", it.requestMethod)
            assertTrue(it.closed)
        }
    }

    @Test fun noRedirectOrFalseReceipt() {
        val report = checkNotNull(AnswerReport.review("a", "a", "other", ""))
        assertFalse(AnswerReportClient { TestConnection(307, report.requestId) }.send(report))
        assertFalse(AnswerReportClient { TestConnection(200, "wrong") }.send(report))
        assertFalse(AnswerReportClient { TestConnection(200, "x".repeat(530)) }.send(report))
    }

    private class TestConnection(private val status: Int, val receipt: String) :
        HttpsURLConnection(URL("https://example.invalid")) {
        val sent = ByteArrayOutputStream()
        var closed = false
        override fun getResponseCode() = status
        override fun getContentType() = "application/json; charset=utf-8"
        override fun getContentLengthLong() = -1L
        override fun getOutputStream() = sent
        override fun getInputStream() = ByteArrayInputStream(
            JSONObject().put("accepted", true).put("requestId", receipt).toString().toByteArray(),
        )
        override fun connect() {}
        override fun disconnect() { closed = true }
        override fun usingProxy() = false
        override fun getCipherSuite() = "test"
        override fun getLocalCertificates(): Array<Certificate>? = null
        override fun getServerCertificates(): Array<Certificate> = emptyArray()
    }
}
