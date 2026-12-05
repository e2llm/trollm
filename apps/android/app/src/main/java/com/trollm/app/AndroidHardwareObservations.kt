package com.trollm.app

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import android.os.Process
import android.os.SystemClock
import java.io.File
import uniffi.trollm_uniffi.DiagnosticAbi
import uniffi.trollm_uniffi.DiagnosticHardwareInventory
import uniffi.trollm_uniffi.DiagnosticHardwareSample

/** Called by the diagnostic observer only after checking active worker consent and the sample cap. */
internal object AndroidHardwareObservations {
    private val batteryFilter by lazy { IntentFilter(Intent.ACTION_BATTERY_CHANGED) }
    private val peakRssField = Regex("""VmHWM:\s+([0-9]+)\s+kB\s*""")
    private val headroom = ThermalHeadroomSampler()
    @Volatile private var inventory: DiagnosticHardwareInventory? = null

    fun capture(context: Context, pssKib: UInt?, thermalStatus: UInt?): DiagnosticHardwareSample {
        val memory = runCatching {
            context.getSystemService(ActivityManager::class.java)?.let { manager ->
                ActivityManager.MemoryInfo().also(manager::getMemoryInfo)
            }
        }.getOrNull()
        val rss = runCatching {
            File("/proc/self/status").inputStream().use { input ->
                parsePeakRssKib(input.readNBytes(4096).toString(Charsets.US_ASCII))
            }
        }.getOrNull()
        val battery = runCatching { context.getSystemService(BatteryManager::class.java) }.getOrNull()
        val state = runCatching { context.registerReceiver(null, batteryFilter) }.getOrNull()
        val batteryState = state?.takeUnless {
            it.hasExtra(BatteryManager.EXTRA_PRESENT) && !it.getBooleanExtra(BatteryManager.EXTRA_PRESENT, true)
        }
        val plugged = state?.getIntExtra(BatteryManager.EXTRA_PLUGGED, -1)?.takeIf { it >= 0 }?.let { it != 0 }
        return DiagnosticHardwareSample(
            processPssKib = pssKib,
            thermalStatus = thermalStatus,
            processCpuTimeMs = runCatching { Process.getElapsedCpuTime() }
                .getOrNull()?.takeIf { it >= 0 }?.toULong(),
            processPeakRssKib = rss,
            systemAvailableBytes = memory?.availMem?.takeIf { it >= 0 }?.toULong(),
            systemTotalBytes = memory?.totalMem?.takeIf { it > 0 }?.toULong(),
            systemLowMemory = memory?.lowMemory,
            batteryChargeCounterMicroampereHours = runCatching {
                battery?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CHARGE_COUNTER)
                    ?.takeUnless { it == Int.MIN_VALUE }
            }.getOrNull(),
            batteryEnergyCounterNanowattHours = runCatching {
                battery?.getLongProperty(BatteryManager.BATTERY_PROPERTY_ENERGY_COUNTER)
                    ?.takeUnless { it == Long.MIN_VALUE }
            }.getOrNull(),
            batteryCharging = runCatching { battery?.isCharging }.getOrNull(),
            batteryPlugged = plugged,
            batteryTemperatureDeciC = batteryState?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Int.MIN_VALUE)
                ?.takeUnless { it == Int.MIN_VALUE },
            batteryVoltageMillivolts = batteryState?.getIntExtra(BatteryManager.EXTRA_VOLTAGE, 0)
                ?.takeIf { it > 0 }?.toUInt(),
            batteryCurrentMicroamperes = if (state != null && batteryState == null) null else runCatching {
                battery?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CURRENT_NOW)?.takeUnless { it == Int.MIN_VALUE }
            }.getOrNull(),
            thermalHeadroom = headroom.read(SystemClock.elapsedRealtime()) {
                runCatching { context.getSystemService(PowerManager::class.java)?.getThermalHeadroom(0) }.getOrNull()
            },
            inventory = inventory(context),
        )
    }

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
