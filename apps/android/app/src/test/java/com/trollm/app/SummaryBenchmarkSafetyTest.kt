package com.trollm.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SummaryBenchmarkSafetyTest {
    private val clear = SummaryBenchmarkSafety(21, false, 3, 1, 380, false)

    @Test
    fun requiresDischargingAboveReserveAndSafeThermalState() {
        assertNull(clear.pauseReason())
        assertEquals(BenchmarkPause.POWER, clear.copy(plugged = true).pauseReason())
        assertEquals(BenchmarkPause.POWER, clear.copy(batteryStatus = 2).pauseReason())
        assertEquals(BenchmarkPause.POWER, clear.copy(batteryStatus = 5).pauseReason())
        assertEquals(BenchmarkPause.RESERVE, clear.copy(batteryPercent = 20).pauseReason())
        assertEquals(BenchmarkPause.HEAT, clear.copy(thermalStatus = 2).pauseReason())
        assertEquals(BenchmarkPause.HEAT, clear.copy(batteryTemperatureDeciC = 450).pauseReason())
        assertEquals(BenchmarkPause.MEMORY, clear.copy(lowMemory = true).pauseReason())
    }

    @Test
    fun fullDownloadSizeSelectsPluralWithoutWrappingOrChangingTheDisplayedNumber() {
        assertEquals(0, benchmarkByteQuantity(0))
        assertEquals(1, benchmarkByteQuantity(1))
        assertEquals(Int.MAX_VALUE, benchmarkByteQuantity(Int.MAX_VALUE.toLong()))
        assertEquals(1_512_288, benchmarkByteQuantity(7_353_512_288L))
        assertEquals(1_000_000, benchmarkByteQuantity(7_353_000_000L))
        assertEquals(1_000_001, benchmarkByteQuantity(7_353_000_001L))
    }

    @Test
    fun unknownMeasurementFailsClosed() {
        for (snapshot in listOf(clear.copy(batteryPercent = null), clear.copy(plugged = null),
            clear.copy(batteryStatus = null), clear.copy(thermalStatus = null), clear.copy(lowMemory = null),
            clear.copy(batteryTemperatureDeciC = null))) {
            assertEquals(BenchmarkPause.UNAVAILABLE, snapshot.pauseReason())
        }
    }
}
