package com.trollm.app

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SummaryBenchmarkRetirementTest {
    @Test
    fun androidTimeoutCannotReleaseTicketWhileNativeCallIsStillReturning() {
        val owner = SummaryBenchmarkRetirement()
        assertFalse(owner.retireService())
        assertTrue(owner.serviceRetired)
        assertFalse(owner.nativeReturned)
        assertTrue(owner.returnFromNative())
    }

    @Test
    fun finishedWorkerCannotReleaseTicketUntilServiceRetired() {
        val owner = SummaryBenchmarkRetirement()
        assertFalse(owner.returnFromNative())
        assertFalse(owner.serviceRetired)
        assertTrue(owner.nativeReturned)
        assertTrue(owner.retireService())
    }
}
