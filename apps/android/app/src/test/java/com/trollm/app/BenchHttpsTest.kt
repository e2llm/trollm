package com.trollm.app

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.net.URL
import java.security.cert.Certificate
import javax.net.ssl.HttpsURLConnection
import org.junit.Assert.*
import org.junit.Test

/** Exercise real request construction and response consumption without
 * connecting a socket, looking up a user or reading any phone information. */
class BenchHttpsTest {
    private val token = BenchToken("test-token", "test-user", 1L)

    private class Connection(url: URL, val status: Int, val body: String) : HttpsURLConnection(url) {
        val sent = ByteArrayOutputStream()
        var closed = false
        override fun getResponseCode() = status
        override fun getContentType() = "application/json; charset=utf-8"
        override fun getContentLengthLong() = -1L
        override fun getOutputStream() = sent
        override fun getInputStream() = ByteArrayInputStream(body.toByteArray())
        override fun getErrorStream() = inputStream
        override fun connect() {}
        override fun disconnect() { closed = true }
        override fun usingProxy() = false
        override fun getCipherSuite() = "test"
        override fun getLocalCertificates(): Array<Certificate>? = null
        override fun getServerCertificates(): Array<Certificate> = emptyArray()
    }

    @Test fun tokenAccessReceiptAndSendUseOneGenericAgentAndNoAmbientIdentity() {
        for (endpoint in BenchEndpoint.entries) {
            val connection = Connection(URL(endpoint.url), 200, "{}")
            val wire = BenchHttps { url ->
                assertEquals(endpoint.url, url.toString())
                connection
            }
            val credentials = token.takeUnless { endpoint == BenchEndpoint.TOKEN }
            val body = "{}".toByteArray().takeUnless { endpoint == BenchEndpoint.ACCESS }
            assertEquals(200, wire.request(endpoint, credentials, body).status)
            assertEquals("trollm", connection.getRequestProperty("User-Agent"))
            assertNull(connection.getRequestProperty("Cookie"))
            assertNull(connection.getRequestProperty("Origin"))
            assertNull(connection.getRequestProperty("Referer"))
            assertEquals(credentials?.let { "Bearer ${it.value}" }, connection.getRequestProperty("Authorization"))
            assertEquals(credentials?.subject?.takeIf { body != null }, connection.getRequestProperty("X-Camp-Subject"))
            assertEquals(if (endpoint == BenchEndpoint.SEND) benchDigest(body!!) else null,
                connection.getRequestProperty("X-Camp-Body-SHA256"))
            assertEquals(if (body == null) "GET" else "POST", connection.requestMethod)
            assertArrayEquals(body ?: byteArrayOf(), connection.sent.toByteArray())
            assertFalse(connection.instanceFollowRedirects)
            assertFalse(connection.useCaches)
            assertTrue(connection.closed)
        }
    }

    @Test fun onlyTheCanonicalRawMissCanAuthorizeASeparateRetry() {
        val missing = """{"error":"receipt_not_found"}"""
        fun lookup(response: String) = BenchHttps { Connection(it, 404, response) }
            .request(BenchEndpoint.RECEIPT, token, "{}".toByteArray())
        assertEquals("receipt_not_found", lookup(missing).error)
        for (invalid in listOf("$missing{}", "$missing tail", "$missing\n", " $missing", "null", "",
            """{"error":"receipt_not_found","error":"receipt_not_found"}""",
            """{"error":"other","error":"receipt_not_found"}""",
            """{"error":"receipt_not_found","more":true}""",
            """{'error':'receipt_not_found'}""", """{"error":"not_found"}""")) {
            assertNull(lookup(invalid).error)
        }
    }

    @Test fun aMalformedRejectionCannotClearPendingEvidence() {
        val wire = BenchHttps { Connection(it, 403, """{"error":"request_rejected"} tail""") }
        assertNull(wire.request(BenchEndpoint.SEND, token, "{}".toByteArray()).error)
    }
}
