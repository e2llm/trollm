package com.trollm.app

/** Tracks frozen native starts that can return while Android stops the service. */
internal class ForegroundRunTimeout {
    data class Actions(
        val pause: List<String>,
        val cancelFrozen: Set<String>,
        val unconfirmed: Set<String>,
    )

    private var expired = false
    private val pending = mutableSetOf<String>()
    private val expiredRequests = mutableSetOf<String>()
    private val newSessions = mutableSetOf<String>()

    @Synchronized
    fun beginFrozen(requestId: String) {
        pending += requestId
    }

    @Synchronized
    fun nativeSession(runId: String): Boolean {
        if (expired || runId in expiredRequests) return false
        newSessions += runId
        return true
    }

    @Synchronized
    fun expireFrozen(requestId: String) {
        if (requestId in pending) expiredRequests += requestId
    }

    @Synchronized
    fun finishFrozen(requestId: String, runId: String?) {
        pending -= requestId
        expiredRequests -= requestId
        if (runId != null) newSessions -= runId
    }

    @Synchronized
    fun expire(active: List<String>, frozen: Set<String>): Actions {
        expired = true
        val actions = Actions(
            pause = active.filter { it !in frozen },
            cancelFrozen = frozen.filterTo(mutableSetOf()) { it !in pending } + newSessions,
            unconfirmed = pending.toSet(),
        )
        pending.clear()
        newSessions.clear()
        return actions
    }
}
