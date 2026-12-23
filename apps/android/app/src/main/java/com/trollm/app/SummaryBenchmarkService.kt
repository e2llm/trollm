package com.trollm.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Debug
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import uniffi.trollm_uniffi.SummaryBenchmarkOutcome
import uniffi.trollm_uniffi.SummaryBenchmarkSession

/** The ordinary foreground app owns Summary-30 execution. Only an explicit
 * foreground start or resume admits a worker. The native lease is retained
 * until the in-flight call has returned, including Android timeout handling. */
class SummaryBenchmarkService : Service() {
    private val stop = AtomicReference<BenchmarkPause?>(null)
    private val session = AtomicReference<SummaryBenchmarkSession?>(null)
    private val samplePeak = AtomicReference<PeakPss?>(null)
    private val wakeLease = RunWakeLease()
    private var wakeLock: PowerManager.WakeLock? = null
    private var monitor: ScheduledExecutorService? = null
    private var thermalListener: PowerManager.OnThermalStatusChangedListener? = null
    private var batteryReceiver: BroadcastReceiver? = null
    @Volatile private var ticket: String? = null
    private val retirement = SummaryBenchmarkRetirement()
    private val destroyed get() = retirement.serviceRetired
    private var terminalPause: BenchmarkPause? = null
    private var foregroundEnded = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val requested = intent?.getStringExtra(EXTRA_TICKET)
        when (intent?.action) {
            ACTION_PAUSE -> if (ticket == null) stopSelf(startId) else if (requested == ticket) requestStop(BenchmarkPause.USER)
            ACTION_START -> if (requested != null && ticket == null) {
                val request = SummaryBenchmarkLauncher.take(requested)
                if (request == null) {
                    stopSelf(startId)
                    return START_NOT_STICKY
                }
                ticket = requested
                try {
                    startForeground(NOTIFICATION_ID, notification(getString(R.string.benchmark_notification_starting)))
                    acquireWakeLock()
                    SummaryBenchmarkLauncher.attachStop(requested) { requestStop(BenchmarkPause.USER) }
                    startMonitoring()
                    Thread({ work(requested, request) }, "summary-benchmark").start()
                } catch (_: RuntimeException) {
                    retirement.returnFromNative()
                    terminalPause = BenchmarkPause.START_ERROR
                    foregroundEnded = true
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                }
            } else if (ticket == null) stopSelf(startId)
            else -> if (ticket == null) stopSelf(startId)
        }
        // Background restarts do not authorize model execution.
        return START_NOT_STICKY
    }

    private fun requestStop(reason: BenchmarkPause) {
        if (stop.compareAndSet(null, reason)) {
            runCatching { session.get()?.requestStop() }
            ticket?.let { SummaryBenchmarkLauncher.update(it, pause = reason) }
        }
    }

    private fun work(ticket: String, request: SummaryBenchmarkRequest) {
        var pause: BenchmarkPause? = null
        try {
            val runtime = RuntimeHolder.get(applicationContext)
            val profile = SummaryBenchmarkProfile.parse(runtime.summaryBenchmarkProfileJson())
            pause = if (request.preflight) {
                runPreflight(ticket, request, profile)
            } else {
                runCampaign(ticket, request, profile)
            }
        } catch (_: Exception) {
            pause = stop.get() ?: BenchmarkPause.STORAGE
        } finally {
            session.getAndSet(null)?.destroy()
            stopMonitoring()
            releaseWakeLock()
            mainExecutor.execute {
                terminalPause = pause
                if (retirement.returnFromNative()) finishTicket() else {
                    foregroundEnded = true
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                }
            }
        }
    }

    private fun acquireSession(deadlineMs: Long, preflight: Boolean): SummaryBenchmarkSession? {
        val native = runCatching {
            val runtime = RuntimeHolder.get(applicationContext)
            check(UnconfirmedForeground.reconcileBeforeStart(runtime))
            runtime.startSummaryBenchmark(deadlineMs.toULong(), preflight)
        }
            .getOrNull() ?: return null
        session.set(native)
        if (stop.get() != null) native.requestStop()
        return native
    }

    private fun runPreflight(ticket: String, request: SummaryBenchmarkRequest, profile: SummaryBenchmarkProfile): BenchmarkPause? {
        val preflight = SummaryBenchmarkPreflight(applicationContext, currentBenchmarkBuild())
        val native = acquireSession(300_000, true) ?: return BenchmarkPause.WORKER_BUSY
        for (cell in profile.schedule.take(6)) {
            val before = SummaryBenchmarkSafety.read(applicationContext)
            val gate = stop.get() ?: before.pauseReason()
            if (gate != null) return gate
            preflight.save(cell.configId, BenchmarkOutcome.RUNNING)
            SummaryBenchmarkLauncher.update(ticket, cell.number)
            updateNotification(getString(R.string.benchmark_checking_models, cell.number))
            val path = request.paths[cell.configId]
            val result = path?.let { runCatching { native.runCall(cell.number.toUInt(), it) }.getOrNull() }
            val after = SummaryBenchmarkSafety.read(applicationContext)
            after.pauseReason()?.let(::requestStop)
            val outcome = when {
                stop.get() != null -> BenchmarkOutcome.INTERRUPTED
                path == null -> BenchmarkOutcome.BLOCKED
                result == null -> BenchmarkOutcome.FAILED
                else -> result.outcome.toLocal()
            }
            preflight.save(cell.configId, outcome)
            SummaryBenchmarkLauncher.update(ticket, cell.number)
            if (stop.get() != null) return stop.get()
        }
        return null
    }

    private fun runCampaign(ticket: String, request: SummaryBenchmarkRequest, profile: SummaryBenchmarkProfile): BenchmarkPause? {
        val id = checkNotNull(request.campaignId)
        val store = SummaryBenchmarkStorage.get(applicationContext)
        var campaign = store.recover(id, profile)
        if (campaign.build != currentBenchmarkBuild() || campaign.device != currentBenchmarkDevice(applicationContext)) {
            return BenchmarkPause.START_ERROR
        }
        if (campaign.complete) return null
        if (campaign.attemptLimitReached) return BenchmarkPause.ATTEMPT_LIMIT
        // Admission is before the first measured call. It serializes against
        // every ordinary flow and model-check/frozen-replay start or resume.
        val native = acquireSession(campaign.deadlineMs, false) ?: return BenchmarkPause.WORKER_BUSY
        while (!campaign.complete && !campaign.attemptLimitReached) {
            val cell = profile.schedule[campaign.nextNumber - 1]
            val before = SummaryBenchmarkSafety.read(applicationContext)
            val gate = stop.get() ?: before.pauseReason()
            val starting = BenchmarkMeasurements(batteryBefore = before.batteryPercent, thermalBefore = before.thermalStatus)
            if (gate != null) {
                // A gate observed after an explicit start/resume is retained as
                // a blocked attempt. A user pause between calls needs no retry.
                campaign = if (gate == BenchmarkPause.USER) campaign.copy(pause = gate) else campaign.begin(cell, starting)
                    .finish(BenchmarkOutcome.BLOCKED, null, starting.copy(elapsedMs = 0,
                        batteryAfter = before.batteryPercent, thermalAfter = before.thermalStatus), gate)
                store.write(campaign, profile)
                return gate
            }
            val path = request.paths[cell.configId]
            if (filesDir.usableSpace < BENCHMARK_RESULTS_SPACE / 2) {
                campaign = campaign.begin(cell, starting).finish(BenchmarkOutcome.BLOCKED, null,
                    starting.copy(elapsedMs = 0), BenchmarkPause.STORAGE)
                store.write(campaign, profile)
                return BenchmarkPause.STORAGE
            }
            campaign = campaign.begin(cell, starting)
            store.write(campaign, profile) // durable pending attempt before any native work
            SummaryBenchmarkLauncher.update(ticket, cell.number, campaign = campaign)
            updateNotification(getString(R.string.benchmark_current, cell.number, cell.configId, cell.taskId))
            val peak = PeakPss()
            samplePeak.set(peak)
            peak.sample()
            val started = SystemClock.elapsedRealtime()
            val result = path?.let { runCatching { native.runCall(cell.number.toUInt(), it) }.getOrNull() }
            val elapsed = SystemClock.elapsedRealtime() - started
            val stopAtReturn = stop.get()
            peak.sample()
            samplePeak.compareAndSet(peak, null)
            val after = SummaryBenchmarkSafety.read(applicationContext)
            val afterGate = after.pauseReason()
            afterGate?.let(::requestStop)
            val measured = starting.copy(
                elapsedMs = result?.elapsedMs?.toLong() ?: elapsed,
                weightVerifyMs = result?.weightVerifyMs?.toLong(), loadMs = result?.loadMs?.toLong(),
                prepareMs = result?.prepareMs?.toLong(), prefillMs = result?.prefillMs?.toLong(),
                generationMs = result?.generationMs?.toLong(), firstSampledTokenMs = result?.firstSampledTokenMs?.toLong(),
                inputTokens = result?.inputTokens?.toLong(), outputTokens = result?.outputTokens?.toLong(),
                batteryAfter = after.batteryPercent, thermalAfter = after.thermalStatus, peakPssKiB = peak.read(),
            )
            val reason = stop.get()
            // Safety can invalidate the measurement. A user pause or service
            // timeout arriving after a native terminal result preserves that
            // result and stops the campaign before its next cell.
            val unsafe = afterGate != null || stopAtReturn in SAFETY_PAUSES
            val outcome = when {
                unsafe || (reason != null && result == null) -> BenchmarkOutcome.INTERRUPTED
                path == null -> BenchmarkOutcome.BLOCKED
                result == null -> BenchmarkOutcome.FAILED
                else -> result.outcome.toLocal()
            }
            val pending = checkNotNull(campaign.pending)
            // The answer stays in app-private storage and never enters the
            // measurements object. A reply storage error leaves numeric data useful.
            result?.responseText?.let { runCatching { store.saveReply(id, pending, it) } }
            val pause = reason ?: when (outcome) {
                BenchmarkOutcome.BLOCKED -> BenchmarkPause.MODEL_BLOCKED
                BenchmarkOutcome.INTERRUPTED -> BenchmarkPause.RECOVERED
                else -> null
            }
            campaign = campaign.finish(outcome, result?.finish?.takeIf { outcome == BenchmarkOutcome.COMPLETED }, measured, pause)
            store.write(campaign, profile) // commit result before advancing
            SummaryBenchmarkLauncher.update(ticket, cell.number, campaign = campaign)
            if (pause != null) return pause
        }
        val pause = if (campaign.complete) null else BenchmarkPause.ATTEMPT_LIMIT
        if (pause != null) store.write(campaign.copy(pause = pause), profile)
        return pause
    }

    private fun startMonitoring() {
        check(!destroyed)
        val executor = Executors.newSingleThreadScheduledExecutor { work -> Thread(work, "summary-benchmark-safety") }
        monitor = executor
        val filter = IntentFilter().apply {
            addAction(Intent.ACTION_BATTERY_CHANGED)
            addAction(Intent.ACTION_POWER_CONNECTED)
        }
        batteryReceiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                if (intent.action == Intent.ACTION_POWER_CONNECTED) requestStop(BenchmarkPause.POWER)
                else SummaryBenchmarkSafety.read(context).pauseReason()?.let(::requestStop)
            }
        }.also { registerReceiver(it, filter, Context.RECEIVER_NOT_EXPORTED) }
        val power = getSystemService(PowerManager::class.java)
        thermalListener = PowerManager.OnThermalStatusChangedListener { status ->
            if (status >= PowerManager.THERMAL_STATUS_MODERATE) requestStop(BenchmarkPause.HEAT)
        }.also { power?.addThermalStatusListener(mainExecutor, it) }
        executor.scheduleWithFixedDelay({
            runCatching {
                SummaryBenchmarkSafety.read(applicationContext).pauseReason()?.let(::requestStop)
                samplePeak.get()?.sample()
                renewWakeLock()
            }.onFailure { requestStop(BenchmarkPause.UNAVAILABLE) }
        }, 0, 1, TimeUnit.SECONDS)
    }

    @Synchronized
    private fun stopMonitoring() {
        batteryReceiver?.let { runCatching { unregisterReceiver(it) } }
        batteryReceiver = null
        thermalListener?.let { listener -> runCatching { getSystemService(PowerManager::class.java)?.removeThermalStatusListener(listener) } }
        thermalListener = null
        monitor?.shutdownNow()
        monitor = null
    }

    @Synchronized
    private fun acquireWakeLock() {
        val power = requireNotNull(getSystemService(PowerManager::class.java))
        wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "trollm:summary-benchmark").also {
            it.setReferenceCounted(false)
            it.acquire(RunWakeLease.TIMEOUT_MS)
        }
        wakeLease.acquired(SystemClock.elapsedRealtime())
    }

    @Synchronized
    private fun renewWakeLock() {
        if (wakeLease.shouldRenew(SystemClock.elapsedRealtime(), !destroyed && stop.get() == null)) {
            wakeLock?.acquire(RunWakeLease.TIMEOUT_MS)
            wakeLease.acquired(SystemClock.elapsedRealtime())
        }
    }

    @Synchronized
    private fun releaseWakeLock() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        wakeLease.reset()
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        requestStop(BenchmarkPause.SERVICE_TIMEOUT)
        foregroundEnded = true
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        val complete = retirement.retireService()
        if (!complete) requestStop(BenchmarkPause.RECOVERED)
        stopMonitoring()
        releaseWakeLock()
        if (complete) finishTicket()
        super.onDestroy()
    }

    private fun finishTicket() {
        ticket?.let { SummaryBenchmarkLauncher.finish(it, terminalPause) }
        ticket = null
    }

    private fun notification(text: String): Notification {
        val manager = getSystemService(NotificationManager::class.java)!!
        manager.createNotificationChannel(NotificationChannel(CHANNEL_ID,
            getString(R.string.benchmark_notification_channel), NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 451,
            Intent(this, MainActivity::class.java).putExtra(EXTRA_OPEN_BENCHMARK, true)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        // The ticket is included in the data URI, so a stale notification does
        // not resolve to the action for the next worker.
        val pause = PendingIntent.getService(this, 452,
            Intent(this, SummaryBenchmarkService::class.java).setAction(ACTION_PAUSE)
                .setData(android.net.Uri.parse("trollm-benchmark:${ticket}"))
                .putExtra(EXTRA_TICKET, ticket), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(getString(R.string.benchmark_notification_title)).setContentText(text)
            .setSmallIcon(R.drawable.ic_trollm_signal).setOngoing(true).setContentIntent(open)
            .addAction(R.drawable.ic_pause, getString(R.string.benchmark_pause), pause).build()
    }

    private fun updateNotification(text: String) {
        mainExecutor.execute {
            if (!destroyed && !foregroundEnded) runCatching { getSystemService(NotificationManager::class.java)?.notify(NOTIFICATION_ID, notification(text)) }
        }
    }

    private class PeakPss {
        private var peak: Long? = null
        @Synchronized fun sample() {
            val value = runCatching { Debug.MemoryInfo().also(Debug::getMemoryInfo).totalPss.toLong() }
                .getOrNull()?.takeIf { it > 0 } ?: return
            peak = maxOf(peak ?: value, value)
        }
        @Synchronized fun read(): Long? = peak
    }

    companion object {
        internal const val ACTION_START = "com.trollm.app.action.SUMMARY_BENCHMARK_START"
        private const val ACTION_PAUSE = "com.trollm.app.action.SUMMARY_BENCHMARK_PAUSE"
        internal const val EXTRA_TICKET = "summary_benchmark_ticket"
        const val EXTRA_OPEN_BENCHMARK = "summary_benchmark"
        private const val CHANNEL_ID = "summary-benchmark"
        private const val NOTIFICATION_ID = 47
        private val SAFETY_PAUSES = setOf(BenchmarkPause.POWER, BenchmarkPause.RESERVE, BenchmarkPause.HEAT, BenchmarkPause.UNAVAILABLE, BenchmarkPause.MEMORY)
    }
}

private fun SummaryBenchmarkOutcome.toLocal(): BenchmarkOutcome = when (this) {
    SummaryBenchmarkOutcome.COMPLETED -> BenchmarkOutcome.COMPLETED
    SummaryBenchmarkOutcome.TIMEOUT -> BenchmarkOutcome.TIMEOUT
    SummaryBenchmarkOutcome.FAILED -> BenchmarkOutcome.FAILED
    SummaryBenchmarkOutcome.BLOCKED -> BenchmarkOutcome.BLOCKED
    SummaryBenchmarkOutcome.INTERRUPTED -> BenchmarkOutcome.INTERRUPTED
}
