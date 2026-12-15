package com.trollm.app

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AndroidHardwareObservationsTest {
    @Test fun samplerAccountsForReadTimeAndStopsWithItsObserver() = runBlocking {
        var now = 0L
        val starts = mutableListOf<Long>()
        val waits = mutableListOf<Long>()
        val ready = CompletableDeferred<Unit>()
        val sampler = startHardwareSampler(elapsedMs = { now }, waitMs = { ms ->
            waits.add(ms)
            if (waits.size == 3) {
                ready.complete(Unit)
                awaitCancellation()
            }
            now += ms + 10L
        }) {
            starts.add(now)
            when (starts.size) {
                1 -> now += 200L
                2 -> error("unavailable sensor")
                else -> now += 2_500L
            }
        }
        withTimeout(3_000L) { ready.await() }
        sampler.cancelAndJoin()
        assertTrue(sampler.isCancelled)
        assertEquals(listOf(0L, 1_010L, 2_010L), starts)
        assertEquals(listOf(800L, 990L, 1_000L), waits)
    }

    @Test fun headroomCanExceedOneAndOnlyFreshAvailableReadingsAreReturned() {
        val sampler = ThermalHeadroomSampler()
        assertEquals(1.2f, sampler.read(0) { 1.2f })
        assertNull(sampler.read(9_999) { error("read too soon") })
        assertNull(sampler.read(10_000) { Float.NaN })
        assertNull(sampler.read(11_000) { error("unsupported reading must not be retried yet") })
        assertEquals(0f, sampler.read(20_000) { 0f })
        assertNull(sampler.read(30_000) { -0.1f })
    }

    @Test fun selectsOnlyPeakResidentMemoryFromProcessStatus() {
        val status = "Name:\tapp_process\nVmPeak:\t90000 kB\nVmHWM:\t 12800 kB\nVmRSS:\t10000 kB\n"
        assertEquals(12_800uL, AndroidHardwareObservations.parsePeakRssKib(status))
        assertEquals(0uL, AndroidHardwareObservations.parsePeakRssKib("VmHWM:\t0 kB"))
        assertNull(AndroidHardwareObservations.parsePeakRssKib("VmRSS:\t10000 kB"))
        assertNull(AndroidHardwareObservations.parsePeakRssKib("VmHWM:\t12800 MB"))
        assertNull(AndroidHardwareObservations.parsePeakRssKib("VmHWM:\t-1 kB"))
    }
}
