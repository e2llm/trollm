package com.trollm.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class DiagnosticReceiverTest {
    @Test fun canonicalOriginRetainsOnlyHttpsHostAndNonstandardPort() {
        assertEquals("https://example.test", receiverEndpoint(" https://EXAMPLE.TEST:443/ "))
        assertEquals("https://example.test:8443", receiverEndpoint("https://example.test:8443"))
        assertEquals("https://[::1]:8443", receiverEndpoint("https://[::1]:8443"))
    }

    @Test fun rejectsUnscopedDestinations() {
        for (value in listOf(
            "http://example.test", "https://user:secret@example.test", "https://example.test/upload",
            "https://example.test/?token=value", "https://example.test/#branch", "https://example.test:0",
        )) assertTrue(runCatching { receiverEndpoint(value) }.isFailure)
    }
}
