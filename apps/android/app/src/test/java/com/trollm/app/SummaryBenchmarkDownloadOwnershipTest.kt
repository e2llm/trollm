package com.trollm.app

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SummaryBenchmarkDownloadOwnershipTest {
    @Test
    fun cancellationRechecksTheClaimAfterAnotherScreenSharesTheSameDownload() {
        assertTrue(benchmarkCanCancelTransfer(91, 91, 91))
        // Ordinary setup observed the same transfer while the batch was suspended.
        assertFalse(benchmarkCanCancelTransfer(91, -1, 91))
        assertFalse(benchmarkCanCancelTransfer(91, 92, 92))
        assertFalse(benchmarkCanCancelTransfer(91, 91, 92))
        assertFalse(benchmarkCanCancelTransfer(91, -1, -1))
        assertFalse(benchmarkCanCancelTransfer(-1, -1, -1))
    }

    @Test
    fun requiresExactOwnedTransferAndVerifiedExternalFinal() {
        assertTrue(benchmarkOwnsVerifiedTransfer(91, 91, true))
        assertFalse(benchmarkOwnsVerifiedTransfer(91, 92, true))
        assertFalse(benchmarkOwnsVerifiedTransfer(-1, -1, true))
        assertFalse(benchmarkOwnsVerifiedTransfer(91, 91, false))
        // An ordinary flow relinquishes a pending claim by removing its ID.
        assertFalse(benchmarkOwnsVerifiedTransfer(-1, 91, true))
    }
}
