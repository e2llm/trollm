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
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.ForegroundWorkerState
import uniffi.trollm_uniffi.RunPhaseApi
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
    private class Observer(val owner: ForegroundOwner) {
        val failure = ObservationFailureWindow(SystemClock::elapsedRealtime)
        var reader: Job? = null
        var sampler: Job? = null
        var watchdog: Job? = null

        fun stopReading() {
            reader?.cancel()
            reader = null
            sampler?.cancel()
            sampler = null
        }

        fun stop() {
            stopReading()
            watchdog?.cancel()
            watchdog = null
        }
    }

    private val observers = mutableMapOf<String, Observer>()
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
                promote = { startForeground(NOTIFICATION_ID, notification(nativeString(R.string.starting_saved_prompts))) },
                take = FrozenReplayLaunch::take,
                launch = ::startFrozen,
                stopAttempt = { stopAttempt(startId) },
            )
            return START_NOT_STICKY
        }
        val runId = intent?.getStringExtra(EXTRA_RUN_ID)?.takeIf(RunIdentity::valid)
        val generation = intent?.getStringExtra(EXTRA_GENERATION)?.toULongOrNull()?.takeIf { it != 0uL }
        if (runId == null || generation == null || intent?.getStringExtra(EXTRA_PROCESS) != PROCESS_ID) {
            // An unbound or previous-process observer cannot own a future Resume.
            stopUnownedIntent(startId, runId)
            return START_NOT_STICKY
        }
        val runtime = RuntimeHolder.current() ?: run {
            stopUnownedIntent(startId, runId)
            return START_NOT_STICKY
        }
        val owner = ForegroundOwner(runId, false, generation)
        val worker = runCatching {
            runtime.foregroundWorkerStatus(runId, false, generation, false).state
        }.getOrDefault(ForegroundWorkerState.UNKNOWN)
        when (observerAdmission(observers[runId]?.owner?.generation, generation, worker)) {
            ObserverAdmission.ATTACH -> {
                activeRuns.attach(runId)
                startForeground(NOTIFICATION_ID, notification(getString(R.string.notification_run_active), runId))
                acquireWakeLock()
                observe(owner, runtime)
            }
            ObserverAdmission.RETIRE -> {
                if (worker != ForegroundWorkerState.STALE) {
                    UnconfirmedForeground.confirmedNewGeneration(owner)
                }
                UnconfirmedForeground.resolved(owner)
                detach(runId)
            }
            ObserverAdmission.IGNORE -> {
                if (worker == ForegroundWorkerState.STALE || worker == ForegroundWorkerState.INACTIVE ||
                    worker == ForegroundWorkerState.PAUSED) UnconfirmedForeground.resolved(owner)
                stopUnownedIntent(startId, runId)
            }
        }
        // A cold process needs an explicit UI resume, not an observer of stale status.
        return START_NOT_STICKY
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    private fun startFrozen(requestId: String, request: FrozenReplayStart) {
        foregroundTimeout.beginFrozen(requestId)
        frozenOwners += requestId
        activeRuns.attach(requestId)
        frozenStarting = requestId
        // Native admission can itself block before it returns a replay ID.
        scope.launch(Dispatchers.Main) {
            delay(90_000L)
            if (!destroyed && frozenStarting == requestId) {
                foregroundTimeout.expireFrozen(requestId)
                FrozenReplayLaunch.markUnconfirmed(requestId)
                UnconfirmedForeground.mark(ForegroundOwner(requestId, true, null))
                frozenStarting = null
                detach(requestId)
            }
        }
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
                        check(UnconfirmedForeground.reconcileBeforeStart(runtime)) {
                            nativeString(R.string.a_previous_foreground_worker_is_still_unconfirmed, english = "A previous foreground worker is still unconfirmed.")
                        }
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
                                    val owner = ForegroundOwner(id, true, null)
                                    UnconfirmedForeground.mark(owner)
                                    requestRecovery(listOf(owner), runtime)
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
                    val stillOwned = !destroyed && frozenStarting == requestId
                    foregroundTimeout.finishFrozen(requestId, runId)
                    if (!stillOwned && runId != null) {
                        val owner = ForegroundOwner(runId, true, null)
                        UnconfirmedForeground.mark(owner)
                        requestRecovery(listOf(owner), checkNotNull(observerRuntime))
                        FrozenReplayLaunch.finish(requestId, FrozenReplayLaunchState.Unconfirmed)
                    } else {
                        FrozenReplayLaunch.finish(requestId, outcome)
                    }
                    if (!stillOwned) return@withContext
                    frozenStarting = null
                    if (runId != null) {
                        // The claimed ticket and the native session share an
                        // ID. Keep the existing foreground owner on success.
                        observe(ForegroundOwner(runId, true, null), checkNotNull(observerRuntime))
                    } else {
                        detach(requestId, updateNotification = false)
                    }
                }
            }
        }
    }

    private fun observe(owner: ForegroundOwner, runtime: TrollmRuntime) {
        val runId = owner.id
        val previousGeneration = observers[runId]?.owner?.generation
        if (previousGeneration != null && (owner.generation == null || owner.generation < previousGeneration)) return
        observers.remove(runId)?.stop()
        val observer = Observer(owner)
        observers[runId] = observer
        UnconfirmedForeground.confirmedNewGeneration(owner)
        observer.sampler = scope.startHardwareSampler {
            ForegroundReadGate.read(runId, sampling = true) {
                DeviceDiagnostics.sample(applicationContext, runtime, runId)
            }
        }
        observer.reader = scope.launch(Dispatchers.Main) {
            var cursor = 0uL
            var previousText = getString(R.string.notification_run_active)
            val backoff = RunObservationBackoff()
            while (isActive && current(observer)) {
                val presentation = ForegroundReadGate.read(runId) {
                    withContext(Dispatchers.IO) {
                        runCatching {
                            if (owner.frozen) {
                                val status = FrozenReplayStatus.parse(runId, runtime.frozenReplayStatus(runId))
                                val text = if (status.planned == 1) nativeString(R.string.running_a_saved_prompt)
                                    else nativeString(R.string.running_saved_prompts_value_value, status.completed, status.planned)
                                status.workerActive to text
                            } else {
                                val observation = runtime.observeRun(runId, cursor)
                                val status = observation.status
                                cursor = status.lastSeq
                                val run = presentRun(status.phase, status.workerActive, status.activity,
                                    remoteToolDenial = status.remoteToolDenial)
                                // A terminal phase can precede native teardown.
                                (status.workerActive && status.phase !is RunPhaseApi.Paused) to run.text
                            }
                        }.getOrNull()
                    }
                }
                if (!current(observer)) return@launch
                val ownership = runCatching {
                    runtime.foregroundWorkerStatus(runId, owner.frozen, owner.generation, false).state
                }.getOrDefault(ForegroundWorkerState.UNKNOWN)
                if (ownership == ForegroundWorkerState.STALE) {
                    UnconfirmedForeground.resolved(owner)
                    detach(runId)
                    return@launch
                }
                if (presentation != null) {
                    observer.failure.succeeded()
                    UnconfirmedForeground.resolved(owner)
                    if (!presentation.first) {
                        detach(runId)
                        return@launch
                    }
                    if (wakeLease.shouldRenew(SystemClock.elapsedRealtime(), true)) {
                        wakeLock?.let {
                            it.acquire(RunWakeLease.TIMEOUT_MS)
                            wakeLease.acquired(SystemClock.elapsedRealtime())
                        }
                    }
                }
                val text = presentation?.second ?: getString(R.string.notification_run_status_unavailable)
                if (text != previousText) {
                    notifyProgress(runId, text)
                    previousText = text
                }
                delay(backoff.afterRead(presentation != null))
            }
        }
        observer.watchdog = scope.launch(Dispatchers.Main) {
            while (current(observer)) {
                delay(1_000L)
                if (!current(observer)) return@launch
                if (observer.failure.beginRecoveryIfDue()) {
                    UnconfirmedForeground.mark(owner)
                    observer.stopReading()
                    notifyProgress(runId, nativeString(R.string.checking_unconfirmed_worker))
                    // The native query does no journal/report reads and never
                    // waits for a native lock. A stale generation cannot pause
                    // a newer explicit Resume.
                    do {
                        val state = runCatching {
                            runtime.foregroundWorkerStatus(runId, owner.frozen, owner.generation, true).state
                        }.getOrDefault(ForegroundWorkerState.UNKNOWN)
                        if (!current(observer)) return@launch
                        if (state == ForegroundWorkerState.INACTIVE || state == ForegroundWorkerState.PAUSED ||
                            state == ForegroundWorkerState.STALE) {
                            UnconfirmedForeground.resolved(owner)
                            detach(runId)
                            return@launch
                        }
                        delay(1_000L)
                    } while (current(observer) && !observer.failure.graceExpired())
                    if (current(observer)) detach(runId)
                    return@launch
                }
            }
        }
    }

    private fun current(observer: Observer): Boolean =
        !destroyed && observers[observer.owner.id] === observer

    private fun notifyProgress(runId: String, text: String) {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        manager.notify(NOTIFICATION_ID, notification(text, runId))
    }

    private fun detach(ownerId: String, updateNotification: Boolean = true) {
        observers.remove(ownerId)?.stop()
        frozenOwners.remove(ownerId)
        if (activeRuns.complete(ownerId)) {
            releaseWakeLock()
            stopAttempt(latestStartId)
        } else if (updateNotification) {
            val owner = checkNotNull(activeRuns.first())
            val text = if (owner in frozenOwners) nativeString(R.string.running_saved_prompts) else getString(R.string.notification_run_active)
            startForeground(NOTIFICATION_ID, notification(text, owner))
        }
    }

    private fun stopUnownedIntent(startId: Int, runId: String?) {
        if (activeRuns.isEmpty()) {
            startForeground(NOTIFICATION_ID, notification(getString(R.string.notification_run_status_unavailable), runId))
            stopAttempt(startId)
        }
    }

    private fun stopAttempt(startId: Int) {
        if (stopSelfResult(startId)) stopForeground(STOP_FOREGROUND_REMOVE)
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        if ((fgsType and ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC) == 0) return
        val work = foregroundTimeout.expire(activeRuns.snapshot(), frozenOwners)
        destroyed = true
        val owners = observers.values.map { it.owner }
        owners.forEach(UnconfirmedForeground::mark)
        observers.values.forEach(Observer::stop)
        observers.clear()
        work.unconfirmed.forEach(FrozenReplayLaunch::markUnconfirmed)
        frozenStarting = null
        scope.cancel()
        releaseWakeLock()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
        // The platform allows only a few seconds to stop. Cooperative
        // pause/cancel respects the native mutation and recovery boundary.
        RuntimeHolder.current()?.let { runtime ->
            requestRecovery(
                owners + work.cancelFrozen.filter { id -> owners.none { it.id == id } }
                    .map { ForegroundOwner(it, true, null) },
                runtime,
            )
        }
    }

    private fun requestRecovery(owners: List<ForegroundOwner>, runtime: TrollmRuntime) {
        owners.forEach { owner ->
            CoroutineScope(Dispatchers.IO).launch {
                val deadline = SystemClock.elapsedRealtime() + 10_000L
                do {
                    val state = runCatching {
                        runtime.foregroundWorkerStatus(owner.id, owner.frozen, owner.generation, true).state
                    }.getOrDefault(ForegroundWorkerState.UNKNOWN)
                    if (state == ForegroundWorkerState.INACTIVE || state == ForegroundWorkerState.PAUSED ||
                        state == ForegroundWorkerState.STALE) {
                        UnconfirmedForeground.resolved(owner)
                        return@launch
                    }
                    delay(1_000L)
                } while (SystemClock.elapsedRealtime() < deadline)
            }
        }
    }

    override fun onDestroy() {
        destroyed = true
        frozenStarting?.let { id ->
            foregroundTimeout.expireFrozen(id)
            FrozenReplayLaunch.markUnconfirmed(id)
        }
        val owners = observers.values.map { it.owner }
        owners.forEach(UnconfirmedForeground::mark)
        observers.values.forEach(Observer::stop)
        observers.clear()
        RuntimeHolder.current()?.let { requestRecovery(owners, it) }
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
        private const val EXTRA_GENERATION = "worker_generation"
        private const val EXTRA_PROCESS = "observer_process"
        private val PROCESS_ID = java.util.UUID.randomUUID().toString()

        internal fun startFrozenReplay(context: Context, requestId: String) {
            context.startForegroundService(Intent(context, RunService::class.java)
                .setAction(ACTION_START_FROZEN)
                .putExtra(EXTRA_FROZEN_REQUEST, requestId))
        }

        /** The fresh worker's immutable receipt cannot name a later Resume. */
        fun startNew(context: Context, runtime: TrollmRuntime, runId: String) {
            runtime.initialForegroundGeneration(runId)?.let { generation ->
                start(context, runId, generation)
            }
        }

        /** Resume returns its generation from the same native admission. */
        fun start(context: Context, runId: String, generation: ULong) {
            val intent = Intent(context, RunService::class.java)
                .putExtra(EXTRA_RUN_ID, runId)
                .putExtra(EXTRA_GENERATION, generation.toString())
                .putExtra(EXTRA_PROCESS, PROCESS_ID)
            context.startForegroundService(intent)
        }
    }
}
