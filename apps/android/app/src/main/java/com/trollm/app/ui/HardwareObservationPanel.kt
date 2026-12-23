package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeDisplayLocale
import com.trollm.app.nativeQuantity
import com.trollm.app.nativeString

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalConfiguration
import org.json.JSONArray
import org.json.JSONObject
import java.text.NumberFormat
import java.util.Locale

/** A read-only view of the saved worker checkpoint. Opening it never samples the device. */
@Composable
internal fun HardwareObservationPanel(report: JSONObject) {
    var expanded by rememberSaveable(report.optString("workerId")) { mutableStateOf(false) }
    DisclosureRow(nativeString(R.string.device_measurements), expanded) { expanded = !expanded }
    if (expanded) {
        val locale = LocalConfiguration.current.locales[0]
        val lines = remember(report, locale) { hardwareObservationLines(report, locale) }
        ContentCard {
            for ((label, value) in lines) {
                Text(label, style = MaterialTheme.typography.titleSmall)
                Text(value, style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}

internal fun hardwareObservationLines(report: JSONObject, locale: Locale = nativeDisplayLocale()): List<Pair<String, String>> {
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
        fun label(side: String) = (pair.optJSONObject(side)?.opt("value") as? Boolean)?.let { if (it) nativeString(R.string.yes, english = "Yes") else nativeString(R.string.no, english = "No") }
        val endpoints = "${label("first") ?: return null} → ${label("last") ?: return null}"
        val observed = pair.number("observedSamples") ?: return endpoints
        val changed = pair.opt("changedWhileObserved") as? Boolean ?: return endpoints
        val stability = if (changed) nativeString(R.string.changed_during_sampling, english = "changed during sampling") else nativeString(R.string.same_at_each_sample, english = "same at each sample")
        return nativeString(R.string.value_value_samples_value, endpoints, observed, stability, english = "%1\$s · %2\$s samples · %3\$s")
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
        val count = nativeQuantity(R.plurals.readings_count, readings.size, "%1\$d reading", "%1\$d readings")
        return listOf(range, unit).filter(String::isNotEmpty).joinToString(" ") + " · $count"
    }
    fun nonempty(vararg values: String?) = values.filterNotNull().filter { it.isNotBlank() }.joinToString(" · ").takeIf { it.isNotEmpty() }
    val thermalNames = listOf(nativeString(R.string.none, english = "None"), nativeString(R.string.thermal_light, english = "Light"), nativeString(R.string.moderate, english = "Moderate"), nativeString(R.string.severe, english = "Severe"), nativeString(R.string.critical, english = "Critical"), nativeString(R.string.emergency, english = "Emergency"), nativeString(R.string.shutdown, english = "Shutdown"))
    return buildList {
        nonempty(device?.optString("manufacturer"), device?.optString("model"), device?.optString("socModel"),
            device?.optString("abi"))?.let { add(nativeString(R.string.reported_device, english = "Reported device") to it) }
        val models = report.optJSONArray("models")
        val configured = (0 until minOf(models?.length() ?: 0, 128)).mapNotNull { index ->
            models?.optJSONObject(index)?.optString("engine")?.takeIf { it == "llamaCpp" || it == "bitnet" }
        }.distinct()
        if (configured.isNotEmpty()) add(nativeString(R.string.configured_engines, english = "Configured engines") to configured.joinToString(", "))
        val calls = report.optJSONArray("modelCalls")
        val settings = (0 until minOf(calls?.length() ?: 0, 128)).mapNotNull { index ->
            calls?.optJSONObject(index)?.optJSONObject("diagnostics")?.optJSONObject("settings")
        }
        val engines = settings.mapNotNull { it.opt("engine") as? String }.filter { it == "llama.cpp" || it == "bitnet-i2s" }.distinct()
        val backends = settings.mapNotNull { it.opt("backend") as? String }.filter { it == "cpu" }.distinct()
        if ((calls?.length() ?: 0) > 0) {
            add(nativeString(R.string.engine_reported_by_model_calls, english = "Engine reported by model calls") to engines.joinToString(", ").ifEmpty { nativeString(R.string.unreported, english = "Unreported") })
            add(nativeString(R.string.backend_reported_by_model_calls, english = "Backend reported by model calls") to backends.joinToString(", ").ifEmpty { nativeString(R.string.unreported, english = "Unreported") })
        }
        val windows = if (samples.isEmpty()) null else samples.first().number("offsetMs")?.let { first ->
            samples.last().number("offsetMs")?.let { last -> nativeString(R.string.value_value_ms_into_this_worker, first, last, english = "%1\$s–%2\$s ms into this worker") }
        }
        val omitted = report.number("omittedDeviceSamples")
        add(nativeString(R.string.observation_coverage, english = "Observation coverage") to listOfNotNull(nativeString(R.string.value_saved_samples, samples.size, english = "%1\$s saved samples"), windows, omitted?.let { nativeString(R.string.value_omitted, it, english = "%1\$s omitted") }).joinToString(" · "))
        samples.mapNotNull { it.number("processPssKiB") }.maxOrNull()?.let {
            add(nativeString(R.string.peak_sampled_process_pss, english = "Peak sampled process PSS") to "${numbers.format(it / 1024.0)} MiB")
        }
        val thermal = samples.mapNotNull { row -> row.number("thermalStatus")?.takeIf { it in 0L..6L }?.toInt() }
        if (thermal.isNotEmpty()) add(nativeString(R.string.thermal_status, english = "Thermal status") to
            nativeString(R.string.value_first_value_highest_value_last, thermalNames[thermal.first()], thermalNames[thermal.max()], thermalNames[thermal.last()], english = "%1\$s first · %2\$s highest · %3\$s last"))
        observedRange("thermalHeadroom", 1.0, "")?.let { add(nativeString(R.string.thermal_headroom_1_severe_throttling, english = "Thermal headroom (1 = severe throttling)") to it) }
        observedRange("batteryTemperatureDeciC", 10.0, "°C")?.let { add(nativeString(R.string.battery_temperature, english = "Battery temperature") to it) }
        observedRange("batteryVoltageMillivolts", 1.0, "mV")?.let { add(nativeString(R.string.battery_voltage, english = "Battery voltage") to it) }
        observedRange("batteryCurrentMicroamperes", 1000.0, "mA")?.let { add(nativeString(R.string.battery_current_negative_discharging, english = "Battery current (negative = discharging)") to it) }
        if (profile == null) return@buildList
        profile.optJSONObject("processCpuTimeMs")?.let { cpu ->
            val first = cpu.optJSONObject("first")?.number("offsetMs")
            val last = cpu.optJSONObject("last")?.number("offsetMs")
            val delta = cpu.number("deltaMs")
            if (first != null && last != null && delta != null && last > first) {
                add(nativeString(R.string.app_process_cpu_time, english = "App process CPU time") to nativeString(R.string.value_ms_across_the_sampled_value_ms, numbers.format(delta), numbers.format(last - first), english = "%1\$s ms across the sampled %2\$s ms"))
            }
        }
        profile.pointValue("processPeakRssKiB")?.let { add(nativeString(R.string.process_lifetime_peak_rss, english = "Process lifetime peak RSS") to "${numbers.format(it / 1024.0)} MiB") }
        val mem = profile.optJSONObject("systemMemory")
        span(mem, "availableBytes", ::mib)?.let { add(nativeString(R.string.system_ram_available_first_last, english = "System RAM available, first → last") to it) }
        mem?.pointValue("minAvailableBytes")?.let { add(nativeString(R.string.lowest_sampled_available_ram, english = "Lowest sampled available RAM") to mib(it)) }
        mem?.optJSONObject("totalBytes")?.pointValue("last")?.let { add(nativeString(R.string.system_ram, english = "System RAM") to mib(it)) }
        (mem?.opt("lowMemoryObserved") as? Boolean)?.let { add(nativeString(R.string.low_memory_signal_during_sampling, english = "Low-memory signal during sampling") to if (it) nativeString(R.string.observed, english = "Observed") else nativeString(R.string.clear_in_samples, english = "Clear in samples")) }
        val battery = profile.optJSONObject("battery")
        flags(battery, "plugged")?.let { add(nativeString(R.string.device_plugged_in_first_last, english = "Device plugged in, first → last") to it) }
        flags(battery, "charging")?.let { add(nativeString(R.string.device_charging_first_last, english = "Device charging, first → last") to it) }
        span(battery, "chargeCounterMicroampereHours") { "${numbers.format(it)} µAh" }?.let { add(nativeString(R.string.whole_battery_charge_first_last, english = "Whole-battery charge, first → last") to it) }
        span(battery, "energyCounterNanowattHours") { "${numbers.format(it)} nWh" }?.let { add(nativeString(R.string.whole_battery_remaining_energy_first_last, english = "Whole-battery remaining energy, first → last") to it) }
        val inventory = profile.optJSONObject("inventory")
        listOf("supportedAbis" to nativeString(R.string.supported_abis, english = "Supported ABIs"), "cpuFeatures" to nativeString(R.string.reported_cpu_features, english = "Reported CPU features"), "compiledRuntimes" to nativeString(R.string.compiled_runtimes, english = "Compiled runtimes")).forEach { (key, label) ->
            inventory?.optJSONArray(key).labels().takeIf { it.isNotEmpty() }?.let { add(label to it.joinToString(", ")) }
        }
        inventory?.number("advertisedGlesVersion")?.let { add(nativeString(R.string.advertised_opengl_es, english = "Advertised OpenGL ES") to "${it ushr 16}.${it and 0xffff}") }
        inventory?.number("advertisedVulkanVersion")?.let {
            val variant = it ushr 29
            val version = "${(it ushr 22) and 0x7f}.${(it ushr 12) and 0x3ff}.${it and 0xfff}"
            add(nativeString(R.string.advertised_vulkan, english = "Advertised Vulkan") to if (variant == 0L) version else nativeString(R.string.value_variant_value, version, variant, english = "%1\$s (variant %2\$s)"))
        }
    }
}
