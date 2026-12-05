package com.trollm.app.ui

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.util.Locale

class HardwareObservationPanelTest {
    @Test fun sensorRangePreservesUnitsSignsAndMissingReadings() {
        val report = JSONObject("""{"deviceSamples":[
          {"offsetMs":0,"sensors":{"batteryTemperatureDeciC":314,"batteryCurrentMicroamperes":-201000}},
          {"offsetMs":1000,"sensors":{"batteryTemperatureDeciC":321,"batteryVoltageMillivolts":4012,"thermalHeadroom":1.12}}]}""")
        val fields = hardwareObservationLines(report, Locale.US).toMap()
        assertEquals("31.4–32.1 °C · 2 readings", fields["Battery temperature"])
        assertEquals("-201 mA · 1 reading", fields["Battery current (negative = discharging)"])
        assertEquals("4,012 mV · 1 reading", fields["Battery voltage"])
        assertEquals("1.12 · 1 reading", fields["Thermal headroom (1 = severe throttling)"])
    }

    @Test fun olderCheckpointShowsKnownSamplesAndUnreportedBackend() {
        val report = JSONObject("""{"deviceSamples":[{"offsetMs":5,"processPssKiB":2048,"thermalStatus":0}],"modelCalls":[{}],"omittedDeviceSamples":0}""")
        val fields = hardwareObservationLines(report, Locale.US).toMap()
        assertEquals("2 MiB", fields["Peak sampled process PSS"])
        assertEquals("None first · None highest · None last", fields["Thermal status"])
        assertEquals("Unreported", fields["Backend reported by model calls"])
        assertFalse(fields.containsKey("App process CPU time"))
        assertFalse(fields.keys.any { "battery" in it.lowercase() })
    }

    @Test fun processAndBatteryReadingsHaveTheirOwnScopes() {
        val report = JSONObject("""{
            "hardwareProfile":{"format":"trollm.android-hardware-profile.v1",
             "processCpuTimeMs":{"first":{"offsetMs":10,"value":100},"last":{"offsetMs":110,"value":230},"deltaMs":130},
             "battery":{"energyCounterNanowattHours":{"first":{"offsetMs":10,"value":300},"last":{"offsetMs":110,"value":0}},
                        "charging":{"first":{"value":false},"last":{"value":false},"observedSamples":3,"changedWhileObserved":true}}},
            "deviceSamples":[{"offsetMs":10},{"offsetMs":110}],"omittedDeviceSamples":0,
            "models":[{"engine":"llamaCpp"}],"modelCalls":[{"diagnostics":{"settings":{"engine":"llama.cpp","backend":null}}}]
        }""")
        val fields = hardwareObservationLines(report, Locale.US).toMap()
        assertEquals("130 ms across the sampled 100 ms", fields["App process CPU time"])
        assertEquals("300 nWh → 0 nWh", fields["Whole-battery remaining energy, first → last"])
        assertEquals("No → No · 3 samples · changed during sampling", fields["Device charging, first → last"])
        assertEquals("Unreported", fields["Backend reported by model calls"])
    }
}
