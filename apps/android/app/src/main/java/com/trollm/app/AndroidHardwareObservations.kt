package com.trollm.app

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.BatteryManager
import android.os.Build
import android.os.Debug
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import uniffi.trollm_uniffi.DiagnosticAbi
import uniffi.trollm_uniffi.DiagnosticHardwareInventory
import uniffi.trollm_uniffi.DiagnosticHardwareSample
import uniffi.trollm_uniffi.HardwareMetric
import uniffi.trollm_uniffi.HardwareReading

/** A child of the current foreground observer. Keep the cadence independent of
 * progress-read backoff and skip missed periods after a long sensor read. */
internal fun CoroutineScope.startHardwareSampler(
    elapsedMs: () -> Long = SystemClock::elapsedRealtime,
    waitMs: suspend (Long) -> Unit = { delay(it) },
    sample: suspend () -> Unit,
) = launch {
    var next = elapsedMs()
    while (isActive) {
        catchingOperation { sample() }
        val now = elapsedMs()
        next += 1_000L
        if (next <= now) next = now + 1_000L
        waitMs(next - now)
    }
}

/** Called by the diagnostic observer only after checking active worker consent and the sample cap. */
internal object AndroidHardwareObservations {
    private val batteryFilter by lazy { IntentFilter(Intent.ACTION_BATTERY_CHANGED) }
    private val peakRssField = Regex("""VmHWM:\s+([0-9]+)\s+kB\s*""")
    private val headroom = ThermalHeadroomSampler()
    @Volatile private var inventory: DiagnosticHardwareInventory? = null

    data class Poll(
        val startedNs: ULong,
        val sample: DiagnosticHardwareSample,
        val readings: List<HardwareReading>,
    )

    private data class Read<T>(val value: T?, val startNs: ULong, val endNs: ULong) {
        fun reading(metric: HardwareMetric, number: Number?): HardwareReading? =
            number?.let { HardwareReading(endNs, startNs, metric, it.toDouble()) }
    }

    private fun <T> timed(measure: () -> T?): Read<T> {
        val started = SystemClock.elapsedRealtimeNanos().toULong()
        val result = runCatching(measure).getOrNull()
        return Read(result, started, SystemClock.elapsedRealtimeNanos().toULong())
    }

    fun capture(context: Context): Poll {
        val started = SystemClock.elapsedRealtimeNanos().toULong()
        val pss = timed {
            Debug.MemoryInfo().also(Debug::getMemoryInfo).totalPss.takeIf { it > 0 }
        }
        val thermal = timed {
            context.getSystemService(PowerManager::class.java)?.currentThermalStatus?.takeIf { it in 0..6 }
        }
        val memory = timed {
            context.getSystemService(ActivityManager::class.java)?.let { manager ->
                ActivityManager.MemoryInfo().also(manager::getMemoryInfo)
            }
        }
        val rss = timed {
            File("/proc/self/status").inputStream().use { input ->
                parsePeakRssKib(input.readNBytes(4096).toString(Charsets.US_ASCII))
            }
        }
        val cpuTime = timed { Process.getElapsedCpuTime().takeIf { it >= 0 } }
        val battery = runCatching { context.getSystemService(BatteryManager::class.java) }.getOrNull()
        val state = timed { context.registerReceiver(null, batteryFilter) }
        val batteryState = state.value?.takeUnless {
            it.hasExtra(BatteryManager.EXTRA_PRESENT) && !it.getBooleanExtra(BatteryManager.EXTRA_PRESENT, true)
        }
        val plugged = state.value?.getIntExtra(BatteryManager.EXTRA_PLUGGED, -1)?.takeIf { it >= 0 }?.let { it != 0 }
        val temperature = batteryState?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Int.MIN_VALUE)
            ?.takeUnless { it == Int.MIN_VALUE }
        val voltage = batteryState?.getIntExtra(BatteryManager.EXTRA_VOLTAGE, 0)?.takeIf { it > 0 }
        val charging = timed { battery?.isCharging }
        val charge = timed {
            battery?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CHARGE_COUNTER)?.takeUnless { it == Int.MIN_VALUE }
        }
        val energy = timed {
            battery?.getLongProperty(BatteryManager.BATTERY_PROPERTY_ENERGY_COUNTER)?.takeUnless { it == Long.MIN_VALUE }
        }
        val current = timed {
            if (state.value != null && batteryState == null) null
            else battery?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CURRENT_NOW)?.takeUnless { it == Int.MIN_VALUE }
        }
        val thermalHeadroom = timed {
            headroom.read(SystemClock.elapsedRealtime()) {
                context.getSystemService(PowerManager::class.java)?.getThermalHeadroom(0)
            }
        }
        val available = memory.value?.availMem?.takeIf { it >= 0 }
        val sample = DiagnosticHardwareSample(
            processPssKib = pss.value?.toUInt(),
            thermalStatus = thermal.value?.toUInt(),
            processCpuTimeMs = cpuTime.value?.toULong(),
            processPeakRssKib = rss.value,
            systemAvailableBytes = available?.toULong(),
            systemTotalBytes = memory.value?.totalMem?.takeIf { it > 0 }?.toULong(),
            systemLowMemory = memory.value?.lowMemory,
            batteryChargeCounterMicroampereHours = charge.value,
            batteryEnergyCounterNanowattHours = energy.value,
            batteryCharging = charging.value,
            batteryPlugged = plugged,
            batteryTemperatureDeciC = temperature,
            batteryVoltageMillivolts = voltage?.toUInt(),
            batteryCurrentMicroamperes = current.value,
            thermalHeadroom = thermalHeadroom.value,
            inventory = inventory(context),
        )
        // Android exposes no underlying sample timestamp for these APIs. In
        // particular the sticky broadcast can return a value read on a prior poll.
        val readings = listOfNotNull(
            state.reading(HardwareMetric.BATTERY_TEMPERATURE, temperature),
            state.reading(HardwareMetric.BATTERY_VOLTAGE, voltage),
            state.reading(HardwareMetric.BATTERY_PLUGGED, plugged?.asCounter()),
            current.reading(HardwareMetric.BATTERY_CURRENT, current.value),
            charge.reading(HardwareMetric.BATTERY_CHARGE, charge.value),
            energy.reading(HardwareMetric.BATTERY_ENERGY, energy.value),
            charging.reading(HardwareMetric.BATTERY_CHARGING, charging.value?.asCounter()),
            thermal.reading(HardwareMetric.THERMAL_STATUS, thermal.value),
            thermalHeadroom.reading(HardwareMetric.THERMAL_HEADROOM, thermalHeadroom.value),
            pss.reading(HardwareMetric.PROCESS_PSS, pss.value),
            rss.reading(HardwareMetric.PROCESS_PEAK_RSS, rss.value?.toLong()),
            cpuTime.reading(HardwareMetric.PROCESS_CPU_TIME, cpuTime.value),
            memory.reading(HardwareMetric.MEMORY_AVAILABLE, available),
        )
        return Poll(started, sample, readings)
    }

    private fun Boolean.asCounter(): Int = if (this) 1 else 0

    private fun inventory(context: Context): DiagnosticHardwareInventory = inventory ?: synchronized(this) {
        inventory ?: collectInventory(context).also { inventory = it }
    }

    private fun collectInventory(context: Context): DiagnosticHardwareInventory {
        val features = runCatching { context.packageManager.systemAvailableFeatures }.getOrNull()
        return DiagnosticHardwareInventory(
            supportedAbis = Build.SUPPORTED_ABIS.mapNotNull { abi ->
                when (abi) {
                    "arm64-v8a" -> DiagnosticAbi.ARM64_V8A
                    "armeabi-v7a" -> DiagnosticAbi.ARMEABI_V7A
                    "armeabi" -> DiagnosticAbi.ARMEABI
                    "x86" -> DiagnosticAbi.X86
                    "x86_64" -> DiagnosticAbi.X8664
                    "riscv64" -> DiagnosticAbi.RISCV64
                    else -> null
                }
            }.distinct(),
            advertisedGlesVersion = features?.asSequence()
                ?.filter { it.name == null }
                ?.map { it.reqGlEsVersion.toUInt() }
                ?.filter { it > 0u }
                ?.maxOrNull(),
            advertisedVulkanVersion = features?.asSequence()
                ?.filter { it.name == PackageManager.FEATURE_VULKAN_HARDWARE_VERSION }
                ?.map { it.version.toUInt() }
                ?.filter { it > 0u }
                ?.maxOrNull(),
        )
    }

    // The kernel reports the process-lifetime high-water mark. Only this
    // allowlisted field is selected from the bounded self-process read.
    fun parsePeakRssKib(status: String): ULong? = status.lineSequence().firstNotNullOfOrNull { line ->
        peakRssField.matchEntire(line)?.groupValues?.get(1)?.toULongOrNull()
    }
}

/** The Android thermal service rate-limits queries across workers in this process. */
internal class ThermalHeadroomSampler {
    private var lastAttemptMs: Long? = null

    @Synchronized
    fun read(nowMs: Long, current: () -> Float?): Float? {
        val last = lastAttemptMs
        if (last != null && nowMs - last < 10_000) return null
        lastAttemptMs = nowMs
        return current()?.takeIf { it.isFinite() && it >= 0f }
    }
}
