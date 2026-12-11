package com.trollm.app

/** Continue checking stale progress without treating a failed read as completion. */
internal class RunObservationBackoff {
    private var waitMs = NORMAL_DELAY_MS

    fun afterRead(success: Boolean): Long {
        waitMs = if (success) NORMAL_DELAY_MS else (waitMs * 2).coerceAtMost(MAX_DELAY_MS)
        return waitMs
    }

    private companion object {
        const val NORMAL_DELAY_MS = 1_000L
        const val MAX_DELAY_MS = 30_000L
    }
}
