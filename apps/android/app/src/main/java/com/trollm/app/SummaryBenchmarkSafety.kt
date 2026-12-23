package com.trollm.app

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.PowerManager

/** According to Android's battery status values, 3 is DISCHARGING. Thermal
 * status 2 is MODERATE. The phone profile stops as soon as moderate thermal
 * throttling or unsafe battery temperature is detected. */
internal data class SummaryBenchmarkSafety(
    val batteryPercent: Int?,
    val plugged: Boolean?,
    val batteryStatus: Int?,
    val thermalStatus: Int?,
    val batteryTemperatureDeciC: Int?,
    val lowMemory: Boolean?,
) {
    fun pauseReason(): BenchmarkPause? = when {
        batteryPercent == null || plugged == null || batteryStatus == null || thermalStatus == null ||
            batteryTemperatureDeciC == null || lowMemory == null -> BenchmarkPause.UNAVAILABLE
        plugged || batteryStatus != BatteryManager.BATTERY_STATUS_DISCHARGING -> BenchmarkPause.POWER
        batteryPercent <= 20 -> BenchmarkPause.RESERVE
        thermalStatus >= PowerManager.THERMAL_STATUS_MODERATE || batteryTemperatureDeciC >= 450 -> BenchmarkPause.HEAT
        lowMemory -> BenchmarkPause.MEMORY
        else -> null
    }

    companion object {
        fun read(context: Context): SummaryBenchmarkSafety {
            val battery = runCatching { context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) }
                .getOrNull()?.takeIf { it.getBooleanExtra(BatteryManager.EXTRA_PRESENT, false) }
            val level = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
            val scale = battery?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
            val percent = if (scale > 0 && level in 0..scale) (100L * level / scale).toInt() else null
            val plugged = battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, -1)?.takeIf { it >= 0 }?.let { it != 0 }
            val batteryStatus = battery?.getIntExtra(BatteryManager.EXTRA_STATUS, -1)?.takeIf { it in 1..5 }
            val temperature = battery?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Int.MIN_VALUE)
                ?.takeIf { it in -500..1000 }
            val thermal = runCatching { context.getSystemService(PowerManager::class.java)?.currentThermalStatus }
                .getOrNull()?.takeIf { it in 0..6 }
            val memory = runCatching {
                context.getSystemService(ActivityManager::class.java)?.let { manager ->
                    ActivityManager.MemoryInfo().also(manager::getMemoryInfo).lowMemory
                }
            }.getOrNull()
            return SummaryBenchmarkSafety(percent, plugged, batteryStatus, thermal, temperature, memory)
        }
    }
}
