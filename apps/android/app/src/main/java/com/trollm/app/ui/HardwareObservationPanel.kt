package com.trollm.app.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import org.json.JSONArray
import org.json.JSONObject
import java.text.NumberFormat
import java.util.Locale

/** A read-only view of the saved worker checkpoint. Opening it never samples the device. */
@Composable
internal fun HardwareObservationPanel(report: JSONObject) {
    var expanded by rememberSaveable(report.optString("workerId")) { mutableStateOf(false) }
    DisclosureRow("Device measurements", expanded) { expanded = !expanded }
    if (expanded) {
        val lines = remember(report) { hardwareObservationLines(report) }
        ContentCard {
            for ((label, value) in lines) {
                Text(label, style = MaterialTheme.typography.titleSmall)
                Text(value, style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}

internal fun hardwareObservationLines(report: JSONObject, locale: Locale = Locale.getDefault()): List<Pair<String, String>> {
    val numbers = NumberFormat.getNumberInstance(locale).apply { maximumFractionDigits = 1 }
    val device = report.optJSONObject("device")
    val profile = report.optJSONObject("hardwareProfile")?.takeIf {
        it.optString("format") == "trollm.android-hardware-profile.v1"
    }
    val raw = report.optJSONArray("deviceSamples")
    val samples = (0 until minOf(raw?.length() ?: 0, 300)).mapNotNull { raw?.optJSONObject(it) }
    fun JSONObject.number(key: String): Long? = when (val value = opt(key)) {
        is Int -> value.toLong()
        is Long -> value
        else -> null
    }
    fun JSONObject.pointValue(key: String) = optJSONObject(key)?.number("value")
    fun span(obj: JSONObject?, key: String, format: (Long) -> String): String? {
        val interval = obj?.optJSONObject(key) ?: return null
        val first = interval.pointValue("first") ?: return null
        val last = interval.pointValue("last") ?: return null
        return "${format(first)} → ${format(last)}"
    }
    fun flags(obj: JSONObject?, key: String): String? {
        val pair = obj?.optJSONObject(key) ?: return null
        fun label(side: String) = (pair.optJSONObject(side)?.opt("value") as? Boolean)?.let { if (it) "Yes" else "No" }
        val endpoints = "${label("first") ?: return null} → ${label("last") ?: return null}"
        val observed = pair.number("observedSamples") ?: return endpoints
        val changed = pair.opt("changedWhileObserved") as? Boolean ?: return endpoints
        val stability = if (changed) "changed during sampling" else "same at each sample"
        return "$endpoints · $observed samples · $stability"
    }
    fun JSONArray?.labels(): List<String> = (0 until minOf(this?.length() ?: 0, 16)).mapNotNull { this?.opt(it) as? String }
    fun mib(bytes: Long): String = "${numbers.format(bytes / 1048576.0)} MiB"
    fun observedRange(key: String, scale: Double, unit: String): String? {
        val readings = samples.mapNotNull { row -> (row.optJSONObject("sensors")?.opt(key) as? Number)?.toDouble() }
            .filter(Double::isFinite)
        if (readings.isEmpty()) return null
        val formatter = NumberFormat.getNumberInstance(locale).apply { maximumFractionDigits = 2 }
        val low = readings.min()
        val high = readings.max()
        val range = if (low == high) formatter.format(low / scale)
            else "${formatter.format(low / scale)}–${formatter.format(high / scale)}"
        val count = if (readings.size == 1) "1 reading" else "${readings.size} readings"
        return listOf(range, unit).filter(String::isNotEmpty).joinToString(" ") + " · $count"
    }
    fun nonempty(vararg values: String?) = values.filterNotNull().filter { it.isNotBlank() }.joinToString(" · ").takeIf { it.isNotEmpty() }
    val thermalNames = listOf("None", "Light", "Moderate", "Severe", "Critical", "Emergency", "Shutdown")
    return buildList {
        nonempty(device?.optString("manufacturer"), device?.optString("model"), device?.optString("socModel"),
            device?.optString("abi"))?.let { add("Reported device" to it) }
        val models = report.optJSONArray("models")
        val configured = (0 until minOf(models?.length() ?: 0, 128)).mapNotNull { index ->
            models?.optJSONObject(index)?.optString("engine")?.takeIf { it == "llamaCpp" || it == "bitnet" }
        }.distinct()
        if (configured.isNotEmpty()) add("Configured engines" to configured.joinToString(", "))
        val calls = report.optJSONArray("modelCalls")
        val settings = (0 until minOf(calls?.length() ?: 0, 128)).mapNotNull { index ->
            calls?.optJSONObject(index)?.optJSONObject("diagnostics")?.optJSONObject("settings")
        }
        val engines = settings.mapNotNull { it.opt("engine") as? String }.filter { it == "llama.cpp" || it == "bitnet-i2s" }.distinct()
        val backends = settings.mapNotNull { it.opt("backend") as? String }.filter { it == "cpu" }.distinct()
        if ((calls?.length() ?: 0) > 0) {
            add("Engine reported by model calls" to engines.joinToString(", ").ifEmpty { "Unreported" })
            add("Backend reported by model calls" to backends.joinToString(", ").ifEmpty { "Unreported" })
        }
        val windows = if (samples.isEmpty()) null else samples.first().number("offsetMs")?.let { first ->
            samples.last().number("offsetMs")?.let { last -> "${first}–${last} ms into this worker" }
        }
        val omitted = report.number("omittedDeviceSamples")
        add("Observation coverage" to listOfNotNull("${samples.size} saved samples", windows, omitted?.let { "$it omitted" }).joinToString(" · "))
        samples.mapNotNull { it.number("processPssKiB") }.maxOrNull()?.let {
            add("Peak sampled process PSS" to "${numbers.format(it / 1024.0)} MiB")
        }
        val thermal = samples.mapNotNull { row -> row.number("thermalStatus")?.takeIf { it in 0L..6L }?.toInt() }
        if (thermal.isNotEmpty()) add("Thermal status" to
            "${thermalNames[thermal.first()]} first · ${thermalNames[thermal.max()]} highest · ${thermalNames[thermal.last()]} last")
        observedRange("thermalHeadroom", 1.0, "")?.let { add("Thermal headroom (1 = severe throttling)" to it) }
        observedRange("batteryTemperatureDeciC", 10.0, "°C")?.let { add("Battery temperature" to it) }
        observedRange("batteryVoltageMillivolts", 1.0, "mV")?.let { add("Battery voltage" to it) }
        observedRange("batteryCurrentMicroamperes", 1000.0, "mA")?.let { add("Battery current (negative = discharging)" to it) }
        if (profile == null) return@buildList
        profile.optJSONObject("processCpuTimeMs")?.let { cpu ->
            val first = cpu.optJSONObject("first")?.number("offsetMs")
            val last = cpu.optJSONObject("last")?.number("offsetMs")
            val delta = cpu.number("deltaMs")
            if (first != null && last != null && delta != null && last > first) {
                add("App process CPU time" to "${numbers.format(delta)} ms across the sampled ${numbers.format(last - first)} ms")
            }
        }
        profile.pointValue("processPeakRssKiB")?.let { add("Process lifetime peak RSS" to "${numbers.format(it / 1024.0)} MiB") }
        val mem = profile.optJSONObject("systemMemory")
        span(mem, "availableBytes", ::mib)?.let { add("System RAM available, first → last" to it) }
        mem?.pointValue("minAvailableBytes")?.let { add("Lowest sampled available RAM" to mib(it)) }
        mem?.optJSONObject("totalBytes")?.pointValue("last")?.let { add("System RAM" to mib(it)) }
        (mem?.opt("lowMemoryObserved") as? Boolean)?.let { add("Low-memory signal during sampling" to if (it) "Observed" else "Clear in samples") }
        val battery = profile.optJSONObject("battery")
        flags(battery, "plugged")?.let { add("Device plugged in, first → last" to it) }
        flags(battery, "charging")?.let { add("Device charging, first → last" to it) }
        span(battery, "chargeCounterMicroampereHours") { "${numbers.format(it)} µAh" }?.let { add("Whole-battery charge, first → last" to it) }
        span(battery, "energyCounterNanowattHours") { "${numbers.format(it)} nWh" }?.let { add("Whole-battery remaining energy, first → last" to it) }
        val inventory = profile.optJSONObject("inventory")
        listOf("supportedAbis" to "Supported ABIs", "cpuFeatures" to "Reported CPU features", "compiledRuntimes" to "Compiled runtimes").forEach { (key, label) ->
            inventory?.optJSONArray(key).labels().takeIf { it.isNotEmpty() }?.let { add(label to it.joinToString(", ")) }
        }
        inventory?.number("advertisedGlesVersion")?.let { add("Advertised OpenGL ES" to "${it ushr 16}.${it and 0xffff}") }
        inventory?.number("advertisedVulkanVersion")?.let {
            val variant = it ushr 29
            val version = "${(it ushr 22) and 0x7f}.${(it ushr 12) and 0x3ff}.${it and 0xfff}"
            add("Advertised Vulkan" to if (variant == 0L) version else "$version (variant $variant)")
        }
    }
}
