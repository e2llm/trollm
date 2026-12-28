package com.trollm.app

import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import uniffi.trollm_uniffi.ForegroundWorkerState
import uniffi.trollm_uniffi.TrollmRuntime

/** A stopped history row has no live controls to recover. A missing or
 * stalled observation, pending command or unconfirmed cancel still needs
 * the independent ownership channel even when the evidence reader hangs. */
internal fun needsOwnershipPoll(workerActive: Boolean?, pendingCommand: Boolean, pendingCancel: Boolean) =
    workerActive != false || pendingCommand || pendingCancel

/** The foreground watchdog ticks independently of the potentially blocked evidence reader. */
internal class ObservationFailureWindow(
    private val nowMs: () -> Long,
    private val failureMs: Long = 90_000L,
    private val graceMs: Long = 10_000L,
) {
    private var lastSuccess = nowMs()
    private var recoveryStarted: Long? = null

    fun succeeded() {
        if (recoveryStarted == null) lastSuccess = nowMs()
    }

    fun beginRecoveryIfDue(): Boolean {
        if (recoveryStarted != null || nowMs() - lastSuccess < failureMs) return false
        recoveryStarted = nowMs()
        return true
    }

    fun graceExpired(): Boolean = recoveryStarted?.let { nowMs() - it >= graceMs } == true
}

internal data class ForegroundOwner(val id: String, val frozen: Boolean, val generation: ULong?)

internal enum class ObserverAdmission { ATTACH, RETIRE, IGNORE }

/** Delayed service delivery must never detach a newer observer. */
internal fun observerAdmission(
    existingGeneration: ULong?, requestedGeneration: ULong, state: ForegroundWorkerState,
): ObserverAdmission {
    if (existingGeneration != null && requestedGeneration < existingGeneration) {
        return ObserverAdmission.IGNORE
    }
    return when (state) {
        ForegroundWorkerState.STALE -> if (existingGeneration == requestedGeneration)
            ObserverAdmission.RETIRE else ObserverAdmission.IGNORE
        ForegroundWorkerState.INACTIVE, ForegroundWorkerState.PAUSED ->
            if (existingGeneration != null) ObserverAdmission.RETIRE else ObserverAdmission.IGNORE
        else -> if (existingGeneration == requestedGeneration) ObserverAdmission.IGNORE
            else ObserverAdmission.ATTACH
    }
}

/** Process-wide fence survives a service instance ending with unknown ownership.
 * Process death ends native threads; the original journal remains recoverable. */
internal object UnconfirmedForeground {
    private val pending = mutableMapOf<String, ForegroundOwner>()
    private val mutableIds = MutableStateFlow<Set<String>>(emptySet())
    val ids = mutableIds.asStateFlow()

    @Synchronized
    fun mark(owner: ForegroundOwner) {
        val prior = pending[owner.id]?.generation
        if (prior != null && (owner.generation == null || owner.generation < prior)) return
        pending[owner.id] = owner
        mutableIds.value = pending.keys.toSet()
    }

    @Synchronized
    fun resolved(owner: ForegroundOwner) {
        if (pending[owner.id] == owner) {
            pending.remove(owner.id)
            mutableIds.value = pending.keys.toSet()
        }
    }

    @Synchronized
    fun confirmedNewGeneration(owner: ForegroundOwner) {
        val previous = pending[owner.id] ?: return
        if (owner.generation != null &&
            (previous.generation == null || owner.generation > previous.generation)) {
            resolved(previous)
        }
    }

    fun reconcileBeforeStart(runtime: TrollmRuntime): Boolean {
        val snapshot = synchronized(this) { pending.values.toList() }
        for (owner in snapshot) {
            if (owner.frozen && FrozenReplayLaunch.startInFlight) continue
            val state = runCatching {
                runtime.foregroundWorkerStatus(owner.id, owner.frozen, owner.generation, false).state
            }.getOrDefault(ForegroundWorkerState.UNKNOWN)
            if (state == ForegroundWorkerState.INACTIVE || state == ForegroundWorkerState.PAUSED ||
                state == ForegroundWorkerState.STALE) resolved(owner)
        }
        return synchronized(this) { pending.isEmpty() }
    }
}

/** A blocked native call can outlive its cancelled coroutine. Queue later
 * readers of that owner without starting another native call or blocking the watchdog. */
internal object ForegroundReadGate {
    private data class Entry(val mutex: Mutex = Mutex(), var users: Int = 0)
    private val entries = mutableMapOf<Pair<String, Boolean>, Entry>()

    suspend fun <T> read(id: String, sampling: Boolean = false, operation: suspend () -> T): T {
        val key = id to sampling
        val entry = synchronized(this) {
            entries.getOrPut(key) { Entry() }.also { it.users++ }
        }
        try {
            return entry.mutex.withLock { operation() }
        } finally {
            synchronized(this) {
                entry.users--
                if (entry.users == 0) entries.remove(key)
            }
        }
    }
}
