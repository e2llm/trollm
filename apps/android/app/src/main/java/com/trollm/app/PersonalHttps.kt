package com.trollm.app

import java.io.FilterInputStream
import java.io.InputStream
import java.net.URI
import java.security.KeyStore
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLException
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager

/** An explicit private certificate trust is limited to this HTTPS connection.
 * Platform hostname verification still runs; no WebView or app-wide trust is altered. */
internal class PersonalPinnedCertificate(private val sha256: String) : X509TrustManager {
    init { require(sha256.matches(Regex("[a-f0-9]{64}"))) }

    override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
        val leaf = chain.firstOrNull() ?: throw CertificateException("Certificate required")
        if (authType.isBlank() || MorayPortable.sha(leaf.encoded) != sha256) throw CertificateException("Certificate pin changed")
        leaf.checkValidity()
        val usage = leaf.extendedKeyUsage
        if (usage != null && "1.3.6.1.5.5.7.3.1" !in usage && "2.5.29.37.0" !in usage) {
            throw CertificateException("Certificate does not authorize TLS server use")
        }
    }

    override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {
        throw CertificateException("Client certificates are not used")
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

/** Public mode keeps platform certificate validation and adds the approved leaf SPKI pin
 * during the handshake, before any HTTP headers or body can be transmitted. */
internal class PersonalPinnedPublicKey(
    private val sha256: String,
    private val platform: X509TrustManager,
) : X509TrustManager {
    init { require(sha256.matches(Regex("[a-f0-9]{64}"))) }

    override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
        platform.checkServerTrusted(chain, authType)
        val leaf = chain.firstOrNull() ?: throw CertificateException("Certificate required")
        if (MorayPortable.sha(leaf.publicKey.encoded) != sha256) throw CertificateException("Public key pin changed")
    }

    override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {
        throw CertificateException("Client certificates are not used")
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = platform.acceptedIssuers
}

private fun platformTrust(): X509TrustManager = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm()).apply {
    init(null as KeyStore?)
}.trustManagers.filterIsInstance<X509TrustManager>().single()

internal class PersonalHttps : PersonalWire {
    override fun request(identity: PersonalIdentity, method: String, path: String, grant: PersonalGrant?,
        body: ByteArray?, limit: Int, operation: PersonalOperation): PersonalResponse {
        require(path.matches(Regex("/api/personal/v1(?:/[a-zA-Z0-9_-]+)+")))
        require(method in setOf("GET", "POST", "DELETE") && (body == null || method == "POST" && body.size <= 4096))
        require(limit in 0..MAX_EDITOR_ARCHIVE_BYTES)
        require(grant == null || grant.identity == identity)
        val connection = URI(identity.origin + path).toURL().openConnection() as HttpsURLConnection
        val trust: X509TrustManager = identity.certificateSha256?.let(::PersonalPinnedCertificate)
            ?: PersonalPinnedPublicKey(checkNotNull(identity.publicKeySha256), platformTrust())
        connection.sslSocketFactory = SSLContext.getInstance("TLS").apply {
            init(null, arrayOf(trust), null)
        }.socketFactory
        // Retain HttpsURLConnection's standard hostname verification in both modes.
        connection.instanceFollowRedirects = false
        connection.useCaches = false
        connection.connectTimeout = 15_000
        connection.readTimeout = 15_000
        connection.requestMethod = method
        connection.setRequestProperty("Accept", if (path.endsWith("/bundle")) "application/octet-stream" else "application/json")
        connection.setRequestProperty("Accept-Encoding", "identity")
        connection.setRequestProperty("Cache-Control", "no-store")
        grant?.let {
            connection.setRequestProperty("Authorization", "Bearer ${it.token}")
            connection.setRequestProperty("X-Trollm-Device", it.deviceId)
        }
        val disconnect: () -> Unit = { connection.disconnect() }
        val deadline = System.nanoTime() + 45_000_000_000L
        fun checkRead() {
            operation.requireLive()
            if (System.nanoTime() >= deadline) throw PersonalFailure("CONNECTION_TIMED_OUT")
        }
        try {
            operation.attach(disconnect)
            checkRead()
            if (body != null) {
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json")
                connection.setFixedLengthStreamingMode(body.size)
                connection.outputStream.use { it.write(body) }
            }
            val status = connection.responseCode
            checkRead()
            // Never read or display an error body. The server may include private diagnostics.
            val bytes = if (status in 200..299 && status != 204) {
                val declared = connection.contentLengthLong
                require(declared < 0 || declared <= limit)
                connection.inputStream.use { input ->
                    BundleInput.read(CheckedRead(input, ::checkRead), limit)
                }
            } else byteArrayOf()
            checkRead()
            return PersonalResponse(status, connection.headerFields.filterKeys { it != null }
                .mapKeys { it.key.lowercase() }.mapValues { it.value.joinToString(",") }, bytes)
        } catch (_: SSLException) {
            throw PersonalFailure(if (identity.certificateSha256 != null) "SERVER_CERTIFICATE_REJECTED" else "SERVER_TLS_REJECTED")
        } finally {
            operation.detach(disconnect)
            connection.disconnect()
        }
    }
}

private class CheckedRead(input: InputStream, private val checkRead: () -> Unit) : FilterInputStream(input) {
    override fun read(): Int { checkRead(); return super.read().also { checkRead() } }
    override fun read(bytes: ByteArray, offset: Int, length: Int): Int {
        checkRead()
        return super.read(bytes, offset, length).also { checkRead() }
    }
}
