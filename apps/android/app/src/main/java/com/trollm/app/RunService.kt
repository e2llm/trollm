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
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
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

    private fun startFrozen(requestId: String, request: FrozenReplayStart) {
        frozenOwners += requestId
        activeRuns.attach(requestId)
        frozenStarting = requestId
        try {
            acquireWakeLock()
        } catch (failure: RuntimeException) {
            frozenStarting = null
            FrozenReplayLaunch.finish(
                requestId, FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.PREPARATION),
            )
            detach(requestId, updateNotification = false)
            return
        }
        scope.launch {
            val prepared = catchingOperation {
                RuntimeHolder.get(applicationContext) to DeviceDiagnostics.identity(applicationContext)
            }.getOrNull()
            val outcome = if (prepared == null) {
                FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.PREPARATION)
            } else {
                val (runtime, device) = prepared
                catchingOperation {
                    runtime.startFrozenReplay(
                        request.packJson, request.configurationJson, request.expectedSizeBytes,
                        device, request.includeContent,
                    )
                }.fold(
                    onSuccess = { id ->
                        if (RunIdentity.valid(id)) FrozenReplayLaunchState.Started(id)
                        else FrozenReplayLaunchState.Unconfirmed
                    },
                    onFailure = ::frozenReplayNativeRejection,
                )
            }
            val runId = (outcome as? FrozenReplayLaunchState.Started)?.runId
            withContext(Dispatchers.Main) {
                if (destroyed) return@withContext
                frozenStarting = null
                if (runId != null) {
                    frozenOwners += runId
                    observationVersions[runId] = 1L
                    activeRuns.attach(runId)
                    observe(runId, checkNotNull(prepared).first, frozen = true)
                }
                FrozenReplayLaunch.finish(requestId, outcome)
                detach(requestId, updateNotification = false)
            }
        }
    }

    private fun observe(runId: String, runtime: TrollmRuntime, frozen: Boolean = false) {
        val version = observationVersions[runId]
        scope.launch {
            var cursor = 0uL
            var previousText = getString(R.string.notification_run_active)
            while (isActive) {
                // A repeated start can change the generation without replacing
                // this observer. Snapshot it for each fresh read, not just once.
                val readVersion = withContext(Dispatchers.Main) {
                    observationVersions[runId].takeUnless { destroyed }
                } ?: break
                val presentation = runCatching {
                    runCatching {
                        DeviceDiagnostics.sample(applicationContext, runtime, runId)
                    }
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
                    val (active, text) = presentation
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
                    if (text != previousText) withContext(Dispatchers.Main) {
                        if (!destroyed &&
                            ContextCompat.checkSelfPermission(this@RunService, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) {
                            val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                            manager.notify(NOTIFICATION_ID, notification(text, runId))
                            previousText = text
                        }
                    }
                }
                delay(1000)
            }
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

    override fun onDestroy() {
        destroyed = true
        frozenStarting?.let { FrozenReplayLaunch.finish(it, FrozenReplayLaunchState.Unconfirmed) }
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
            .setSmallIcon(android.R.drawable.stat_notify_sync)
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
