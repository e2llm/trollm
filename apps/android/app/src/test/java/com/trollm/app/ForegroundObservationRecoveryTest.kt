package com.trollm.app

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import uniffi.trollm_uniffi.ForegroundWorkerState

class ForegroundObservationRecoveryTest {
    @Test fun successfulReadRestartsWindowAndHungReadDoesNotNeedToReturn() {
        var clock = 0L
        val watchdog = ObservationFailureWindow({ clock })
        clock = 89_999L
        assertFalse(watchdog.beginRecoveryIfDue())
        watchdog.succeeded()
        clock += 89_999L
        assertFalse(watchdog.beginRecoveryIfDue())
        clock++
        assertTrue(watchdog.beginRecoveryIfDue())
        assertFalse(watchdog.beginRecoveryIfDue())
        // A late success cannot cancel recovery already requested.
        watchdog.succeeded()
        clock += 9_999L
        assertFalse(watchdog.graceExpired())
        clock++
        assertTrue(watchdog.graceExpired())

        val replacement = ObservationFailureWindow({ clock })
        assertFalse(replacement.beginRecoveryIfDue())
        clock += 90_000L
        assertTrue(replacement.beginRecoveryIfDue())
    }

    @Test fun stalledReadDoesNotStartAnotherNativeReadForSameOwnerOrBlockOtherOwners() = runBlocking {
        val release = CompletableDeferred<Unit>()
        var first = 0
        var replacement = 0
        var other = 0
        val stalled = launch(start = CoroutineStart.UNDISPATCHED) {
            ForegroundReadGate.read("one") { first++; release.await() }
        }
        val newer = launch(start = CoroutineStart.UNDISPATCHED) {
            ForegroundReadGate.read("one") { replacement++ }
        }
        ForegroundReadGate.read("two") { other++ }
        assertEquals(1, first)
        assertEquals(0, replacement)
        assertEquals(1, other)
        release.complete(Unit)
        stalled.join()
        newer.join()
        assertEquals(1, replacement)
    }

    @Test fun repeatedAdmissionDoesNotResetExistingWatchdog() {
        assertEquals(ObserverAdmission.IGNORE, observerAdmission(12uL, 12uL, ForegroundWorkerState.ACTIVE))
        assertEquals(ObserverAdmission.IGNORE, observerAdmission(12uL, 12uL, ForegroundWorkerState.UNKNOWN))
    }

    @Test fun staleServiceIntentNeverRetiresANewerObserver() {
        assertEquals(ObserverAdmission.IGNORE, observerAdmission(12uL, 11uL, ForegroundWorkerState.STALE))
        assertEquals(ObserverAdmission.IGNORE, observerAdmission(12uL, 11uL, ForegroundWorkerState.INACTIVE))
        assertEquals(ObserverAdmission.IGNORE, observerAdmission(12uL, 13uL, ForegroundWorkerState.STALE))
        assertEquals(ObserverAdmission.RETIRE, observerAdmission(12uL, 12uL, ForegroundWorkerState.STALE))
        assertEquals(ObserverAdmission.RETIRE, observerAdmission(12uL, 13uL, ForegroundWorkerState.PAUSED))
        assertEquals(ObserverAdmission.ATTACH, observerAdmission(12uL, 13uL, ForegroundWorkerState.ACTIVE))
        assertEquals(ObserverAdmission.IGNORE, observerAdmission(null, 11uL, ForegroundWorkerState.INACTIVE))
    }

    @Test fun expiredFrozenRequestCannotBeAcceptedAfterLateStart() {
        val timeout = ForegroundRunTimeout()
        timeout.beginFrozen("old")
        timeout.expireFrozen("old")
        assertFalse(timeout.nativeSession("old"))
        timeout.finishFrozen("old", null)
        timeout.beginFrozen("new")
        assertTrue(timeout.nativeSession("new"))
    }
}
