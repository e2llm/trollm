package com.trollm.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AndroidHardwareObservationsTest {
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
