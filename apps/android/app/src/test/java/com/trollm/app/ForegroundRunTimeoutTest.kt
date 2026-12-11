package com.trollm.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ForegroundRunTimeoutTest {
    @Test
    fun timeoutPausesOrdinaryWorkAndKeepsInFlightRequestsUnconfirmed() {
        val timeout = ForegroundRunTimeout()
        timeout.beginFrozen("known-ticket")
        assertTrue(timeout.nativeSession("known-session"))
        timeout.finishFrozen("known-ticket", "known-session")
        timeout.beginFrozen("waiting-for-runtime")
        timeout.beginFrozen("waiting-for-main")
        assertTrue(timeout.nativeSession("returned-session"))

        val result = timeout.expire(
            listOf("ordinary", "known-session", "waiting-for-runtime", "waiting-for-main"),
            setOf("known-session", "waiting-for-runtime", "waiting-for-main"),
        )
        assertEquals(listOf("ordinary"), result.pause)
        assertEquals(setOf("known-session", "returned-session"), result.cancelFrozen)
        assertEquals(setOf("waiting-for-runtime", "waiting-for-main"), result.unconfirmed)
        assertFalse(timeout.nativeSession("returned-after-timeout"))
    }
}
