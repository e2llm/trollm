package com.trollm.app

import org.junit.Assert.*
import org.junit.Test
import java.nio.file.Files

class OperatorTrustRootsTest {
    @Test fun absenceUsesSystemTrustAndPresentInvalidFilesFailClosed() {
        val dir = Files.createTempDirectory("trollm-trust-test")
        val path = dir.resolve("mcp-roots.pem")
        try {
            assertNull(OperatorTrustRoots.socketFactory(path))
            for (invalid in listOf(byteArrayOf(), "invalid".toByteArray(),
                "-----BEGIN CERTIFICATE-----\nAA==\n-----END CERTIFICATE-----\n".toByteArray(),
                ByteArray(128 * 1024 + 1))) {
                Files.write(path, invalid)
                try { OperatorTrustRoots.socketFactory(path); fail("invalid roots accepted") }
                catch (_: Exception) { }
            }
            Files.delete(path)
            Files.createDirectory(path)
            try { OperatorTrustRoots.socketFactory(path); fail("directory accepted") }
            catch (_: IllegalArgumentException) { }
            Files.delete(path)
            val target = dir.resolve("other")
            Files.write(target, "invalid".toByteArray())
            Files.createSymbolicLink(path, target)
            try { OperatorTrustRoots.socketFactory(path); fail("symlink accepted") }
            catch (_: IllegalArgumentException) { }
            Files.delete(path)
            Files.delete(target)
        } finally {
            Files.deleteIfExists(path)
            Files.deleteIfExists(dir)
        }
    }
    @Test fun validSyntheticOperatorRootCanAugmentSystemTrust() {
        val path = Files.createTempFile("trollm-public-test-root", ".crt")
        try {
            Files.write(path, TEST_ROOT.toByteArray())
            assertNotNull(OperatorTrustRoots.socketFactory(path))
        } finally { Files.deleteIfExists(path) }
    }

    @Test fun personal_private_trust_only_accepts_the_exact_approved_certificate() {
        val certificate = java.security.cert.CertificateFactory.getInstance("X.509")
            .generateCertificate(TEST_ROOT.byteInputStream()) as java.security.cert.X509Certificate
        val pin = MorayPortable.sha(certificate.encoded)
        val exact = PersonalPinnedCertificate(pin)
        exact.checkServerTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        val wrong = PersonalPinnedCertificate("0".repeat(64))
        assertThrows(java.security.cert.CertificateException::class.java) {
            wrong.checkServerTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        }
        assertThrows(java.security.cert.CertificateException::class.java) {
            exact.checkServerTrusted(emptyArray(), "ECDHE_ECDSA")
        }
        assertThrows(java.security.cert.CertificateException::class.java) {
            exact.checkClientTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        }
    }

    @Test fun public_pin_requires_both_platform_trust_and_exact_leaf_spki() {
        val certificate = java.security.cert.CertificateFactory.getInstance("X.509")
            .generateCertificate(TEST_ROOT.byteInputStream()) as java.security.cert.X509Certificate
        var platformCalls = 0
        var refuse = false
        val platform = object : javax.net.ssl.X509TrustManager {
            override fun checkServerTrusted(chain: Array<java.security.cert.X509Certificate>, authType: String) {
                platformCalls++
                if (refuse) throw java.security.cert.CertificateException("Untrusted chain")
            }
            override fun checkClientTrusted(chain: Array<java.security.cert.X509Certificate>, authType: String) = Unit
            override fun getAcceptedIssuers(): Array<java.security.cert.X509Certificate> = emptyArray()
        }
        val pin = MorayPortable.sha(certificate.publicKey.encoded)
        val exact = PersonalPinnedPublicKey(pin, platform)
        exact.checkServerTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        assertThrows(java.security.cert.CertificateException::class.java) {
            PersonalPinnedPublicKey(MorayPortable.sha(certificate.encoded), platform).checkServerTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        }
        refuse = true
        assertThrows(java.security.cert.CertificateException::class.java) {
            exact.checkServerTrusted(arrayOf(certificate), "ECDHE_ECDSA")
        }
        assertEquals(3, platformCalls)
    }

    companion object {
        // Public synthetic certificate from the MCP loopback fixture; no deployment trust.
        private val TEST_ROOT = """
            -----BEGIN CERTIFICATE-----
            MIIBWzCCAQGgAwIBAgIBATAKBggqhkjOPQQDAjAiMSAwHgYDVQQDDBd0cm9sbG0g
            dGVzdC1vbmx5IHJvb3QgMTAgFw0yMDAxMDEwMDAwMDBaGA8yMTIwMDEwMTAwMDAw
            MFowIjEgMB4GA1UEAwwXdHJvbGxtIHRlc3Qtb25seSByb290IDEwWTATBgcqhkjO
            PQIBBggqhkjOPQMBBwNCAAT0dOsi/OBTc8/IUhDDQxwVWt81yyRer8Q8Mp/gexDy
            87uqS8pRBBSN5lf9tS0mt0DUc0sEJuVCrenfUzv2MULBoyYwJDASBgNVHRMBAf8E
            CDAGAQH/AgEAMA4GA1UdDwEB/wQEAwIBBjAKBggqhkjOPQQDAgNIADBFAiEA++3G
            lrYdCxyXoKKkzts2+t09N8Ln8e0ws8XgzNU5aYECIHcnhEZbbGc3vvCKOGNicrEC
            pg/MdKffm9ZUGuyx0lWR
            -----END CERTIFICATE-----
        """.trimIndent()
    }
}
