package com.trollm.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.TrollmRuntime

/**
 * Foreground service holding a partial wake lock while a run is active
 * (§10). The run executes on Rust-side threads; this service's only jobs
 * are to support execution across UI backgrounding, hold the wake
 * lock, and reflect progress in the notification. It observes the run the
 * same way the UI does: `observe_run` over the UniFFI surface.
 */
class RunService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    // Mutated only on the service main thread, including observer completion.
    private val activeRuns = ActiveRuns()
    private val foregroundTimeout = ForegroundRunTimeout()
    private val observationVersions = mutableMapOf<String, Long>()
    private val frozenOwners = mutableSetOf<String>()
    private var frozenStarting: String? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private val wakeLease = RunWakeLease()
    private var destroyed = false
    private var latestStartId = 0

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        latestStartId = startId
        if (intent?.action == ACTION_START_FROZEN) {
            deliverFrozenReplayStart(
                hasForegroundWork = !activeRuns.isEmpty(),
                requestId = intent.getStringExtra(EXTRA_FROZEN_REQUEST)?.takeIf(RunIdentity::valid),
                promote = { startForeground(NOTIFICATION_ID, notification("Starting saved prompts")) },
                take = FrozenReplayLaunch::take,
                launch = ::startFrozen,
                stopAttempt = { stopAttempt(startId) },
            )
            return START_NOT_STICKY
        }
        val runId = intent?.getStringExtra(EXTRA_RUN_ID)?.takeIf(RunIdentity::valid)
        if (runId == null) {
            if (activeRuns.isEmpty()) stopSelf()
            return START_NOT_STICKY
        }
        observationVersions[runId] = (observationVersions[runId] ?: 0L) + 1L
        if (!activeRuns.attach(runId)) return START_NOT_STICKY
        startForeground(NOTIFICATION_ID, notification(getString(R.string.notification_run_active), runId))
        acquireWakeLock()

        val runtime = RuntimeHolder.get(this)
        observe(runId, runtime)
        // A cold process needs an explicit UI resume, not an observer of stale status.
        return START_NOT_STICKY
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    private fun startFrozen(requestId: String, request: FrozenReplayStart) {
        foregroundTimeout.beginFrozen(requestId)
        frozenOwners += requestId
        activeRuns.attach(requestId)
        frozenStarting = requestId
        try {
            acquireWakeLock()
        } catch (failure: RuntimeException) {
            frozenStarting = null
            foregroundTimeout.finishFrozen(requestId, null)
            FrozenReplayLaunch.finish(
                requestId, FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.PREPARATION),
            )
            detach(requestId, updateNotification = false)
            return
        }
        scope.launch(start = CoroutineStart.ATOMIC) {
            var observerRuntime: TrollmRuntime? = null
            var outcome: FrozenReplayLaunchState = FrozenReplayLaunchState.Unconfirmed
            try {
                val prepared = if (isActive) catchingOperation {
                    RuntimeHolder.get(applicationContext) to DeviceDiagnostics.identity(applicationContext)
                }.getOrNull() else null
                outcome = if (prepared == null || !isActive) {
                    FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.PREPARATION)
                } else {
                    val (runtime, device) = prepared
                    observerRuntime = runtime
                    catchingOperation {
                        RunTemporaryStorage.sweep(applicationContext)
                        runtime.startFrozenReplayWithId(
                            requestId, request.packJson, request.configurationJson, request.expectedSizeBytes,
                            device, request.includeContent,
                        )
                    }.fold(
                        onSuccess = { id ->
                            when {
                                id != requestId -> FrozenReplayLaunchState.Unconfirmed
                                foregroundTimeout.nativeSession(id) -> FrozenReplayLaunchState.Started(id)
                                else -> {
                                    // Android expired the service while native start was returning.
                                    runCatching { runtime.cancelFrozenReplay(id) }
                                    FrozenReplayLaunchState.Unconfirmed
                                }
                            }
                        },
                        onFailure = ::frozenReplayNativeRejection,
                    )
                }
            } finally {
                val runId = (outcome as? FrozenReplayLaunchState.Started)?.runId
                withContext(NonCancellable + Dispatchers.Main) {
                    foregroundTimeout.finishFrozen(requestId, runId)
                    FrozenReplayLaunch.finish(requestId, outcome)
                    if (destroyed) return@withContext
                    frozenStarting = null
                    if (runId != null) {
                        // The claimed ticket and the native session share an
                        // ID. Keep the existing foreground owner on success.
                        observationVersions[runId] = 1L
                        observe(runId, checkNotNull(observerRuntime), frozen = true)
                    } else {
                        detach(requestId, updateNotification = false)
                    }
                }
            }
        }
    }

    private fun observe(runId: String, runtime: TrollmRuntime, frozen: Boolean = false) {
        val version = observationVersions[runId]
        scope.launch {
            var cursor = 0uL
            var previousText = getString(R.string.notification_run_active)
            val backoff = RunObservationBackoff()
            val sampler = startHardwareSampler {
                DeviceDiagnostics.sample(applicationContext, runtime, runId)
            }
            while (isActive) {
                // A repeated start can change the generation without replacing
                // this observer. Snapshot it for each fresh read, not just once.
                val readVersion = withContext(Dispatchers.Main) {
                    observationVersions[runId].takeUnless { destroyed }
                } ?: break
                val presentation = runCatching {
                    if (frozen) {
                        val status = FrozenReplayStatus.parse(runId, runtime.frozenReplayStatus(runId))
                        val text = if (status.planned == 1) {
                            "Running a saved prompt"
                        } else {
                            "Running saved prompts · ${status.completed}/${status.planned}"
                        }
                        status.workerActive to text
                    } else {
                        val observation = runtime.observeRun(runId, cursor)
                        val status = observation.status
                        cursor = status.lastSeq
                        val run = presentRun(status.phase, status.workerActive, status.activity)
                        run.observeInBackground to run.text
                    }
                }.getOrNull() // Read errors keep ownership, but cannot renew the timed lease.
                if (presentation != null) {
                    val (active, _) = presentation
                    if (!active) break
                    withContext(Dispatchers.Main) {
                        if (!destroyed && observationVersions[runId] == readVersion &&
                            wakeLease.shouldRenew(SystemClock.elapsedRealtime(), active)) {
                            wakeLock?.let {
                                it.acquire(RunWakeLease.TIMEOUT_MS)
                                wakeLease.acquired(SystemClock.elapsedRealtime())
                            }
                        }
                    }
                }
                val text = presentation?.second ?: getString(R.string.notification_run_status_unavailable)
                if (text != previousText) withContext(Dispatchers.Main) {
                    if (!destroyed && observationVersions[runId] == readVersion &&
                        ContextCompat.checkSelfPermission(this@RunService, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) {
                        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                        manager.notify(NOTIFICATION_ID, notification(text, runId))
                        previousText = text
                    }
                }
                delay(backoff.afterRead(presentation != null))
            }
            // A resumed observer must never share ownership of sensor polling.
            sampler.cancelAndJoin()
            withContext(Dispatchers.Main) {
                if (destroyed) return@withContext
                // Resume may restart observation while a paused observer is
                // detaching. Honor that newer request before releasing ownership.
                if (observationVersions[runId] != version) {
                    observe(runId, runtime, frozen)
                    return@withContext
                }
                detach(runId)
            }
        }
    }

    private fun detach(ownerId: String, updateNotification: Boolean = true) {
        observationVersions.remove(ownerId)
        frozenOwners.remove(ownerId)
        if (activeRuns.complete(ownerId)) {
            releaseWakeLock()
            stopAttempt(latestStartId)
        } else if (updateNotification) {
            val owner = checkNotNull(activeRuns.first())
            val text = if (owner in frozenOwners) "Running saved prompts" else getString(R.string.notification_run_active)
            startForeground(NOTIFICATION_ID, notification(text, owner))
        }
    }

    private fun stopAttempt(startId: Int) {
        if (stopSelfResult(startId)) stopForeground(STOP_FOREGROUND_REMOVE)
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        if ((fgsType and ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) == 0) return
        val work = foregroundTimeout.expire(activeRuns.snapshot(), frozenOwners)
        destroyed = true
        work.unconfirmed.forEach(FrozenReplayLaunch::markUnconfirmed)
        frozenStarting = null
        scope.cancel()
        releaseWakeLock()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        // The platform allows only a few seconds to stop. Cooperative
        // pause/cancel respects the native mutation and recovery boundary.
        RuntimeHolder.current()?.let { runtime ->
            CoroutineScope(Dispatchers.IO).launch {
                work.pause.forEach { runCatching { runtime.pause(it) } }
                work.cancelFrozen.forEach { runCatching { runtime.cancelFrozenReplay(it) } }
            }
        }
    }

    override fun onDestroy() {
        destroyed = true
        frozenStarting?.let(FrozenReplayLaunch::markUnconfirmed)
        scope.cancel()
        releaseWakeLock()
        super.onDestroy()
    }

    private fun acquireWakeLock() {
        // Repeated starts are not fresh evidence that a worker is still active.
        if (wakeLock != null) return
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "trollm:run").apply {
            // Non-reference-counted reacquisition replaces the timed release;
            // one explicit release still clears the whole lease.
            setReferenceCounted(false)
            acquire(RunWakeLease.TIMEOUT_MS)
        }
        wakeLease.acquired(SystemClock.elapsedRealtime())
    }

    private fun releaseWakeLock() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        wakeLease.reset()
    }

    private fun notification(text: String, runId: String? = null): Notification {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, getString(R.string.channel_runs),
                NotificationManager.IMPORTANCE_LOW)
        )
        val frozen = runId == null || runId in frozenOwners
        val openIntent = PendingIntent.getActivity(
            this, if (frozen) 1 else 0,
            Intent(this, MainActivity::class.java).apply {
                if (frozen) putExtra(EXTRA_FROZEN_REPLAY, true) else putExtra(EXTRA_RUN_ID, runId)
                addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            },
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_trollm_signal)
            .setContentIntent(openIntent)
            .setOngoing(true)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "runs"
        private const val NOTIFICATION_ID = 1
        const val EXTRA_RUN_ID = "run_id"
        const val EXTRA_FROZEN_REPLAY = "frozen_replay"
        private const val ACTION_START_FROZEN = "com.trollm.app.action.START_FROZEN"
        private const val EXTRA_FROZEN_REQUEST = "frozen_request"

        internal fun startFrozenReplay(context: Context, requestId: String) {
            context.startForegroundService(Intent(context, RunService::class.java)
                .setAction(ACTION_START_FROZEN)
                .putExtra(EXTRA_FROZEN_REQUEST, requestId))
        }

        fun start(context: Context, runId: String) {
            val intent = Intent(context, RunService::class.java)
                .putExtra(EXTRA_RUN_ID, runId)
            context.startForegroundService(intent)
        }
    }
}
