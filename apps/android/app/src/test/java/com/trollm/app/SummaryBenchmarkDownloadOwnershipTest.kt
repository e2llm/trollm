package com.trollm.app

import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class SummaryBenchmarkDownloadOwnershipTest {
    private val original = BenchmarkFileStamp("8.42.1024.100.10", "100.11")
    private val replaced = original.copy(stable = "8.43.1024.100.10")
    private val saved = BenchmarkFileMetadata("/models/example.gguf", 1024, 100_000)
    private val bytes = ByteArray(1024) { 1 }
    private val hash = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    @Test
    fun replacementDuringHashingCannotPublishOrAuthorizeAReceiptOrRepair() {
        val dir = Files.createTempDirectory("model-check").toFile()
        try {
            for (publishing in listOf(true, false)) for (validOriginal in listOf(true, false)) {
                val final = dir.resolve("$hash.gguf")
                val candidate = if (publishing) dir.resolve("$hash.download") else final
                val swap = dir.resolve("replacement")
                val bad = ByteArray(bytes.size) { 2 }
                candidate.writeBytes(if (validOriginal) bytes else bad)
                swap.writeBytes(if (validOriginal) bad else bytes)
                Files.setLastModifiedTime(swap.toPath(), Files.getLastModifiedTime(candidate.toPath()))
                var stamp = original
                // ModelFiles.verify calls its checkpoint with the original
                // descriptor open. Keep both size and mtime identical.
                assertThrows(IllegalStateException::class.java) {
                    verifyModelCandidate(candidate, final, bytes.size.toLong(), hash, { stamp }) {
                        if (stamp == original) {
                            Files.move(swap.toPath(), candidate.toPath(), StandardCopyOption.REPLACE_EXISTING)
                            stamp = replaced
                        }
                    }
                }
                assertEquals(replaced, stamp)
                if (publishing) assertFalse(final.exists())
                assertTrue(candidate.readBytes().contentEquals(if (validOriginal) bad else bytes))
            }
        } finally { dir.deleteRecursively() }
    }

    @Test
    fun receiptRequiresTheVerifiedIdentityAtItsFinalPath() {
        val checked = ModelFileSnapshot(saved, original)
        val installed = checked.copy(metadata = saved.copy(path = "/models/$hash.gguf"),
            stamp = original.copy(changeTime = "101.0"))
        assertEquals(saved.path, checked.confirm(checked).cachePath)
        assertEquals(installed.metadata.path, checked.confirm(installed, published = true).cachePath)
        assertThrows(IllegalStateException::class.java) { checked.confirm(installed) }
        for (replacement in listOf(checked.copy(stamp = replaced), checked.copy(stamp = null),
            checked.copy(metadata = saved.copy(modifiedMs = 99L)))) {
            assertThrows(IllegalStateException::class.java) { checked.confirm(replacement) }
            assertThrows(IllegalStateException::class.java) { checked.confirm(replacement, published = true) }
        }
    }

    @Test
    fun unstampedDownloadsCanBeUsedAfterVerificationButNeverCachedOrOwned() {
        val dir = Files.createTempDirectory("model-no-stamp").toFile()
        try {
            val partial = dir.resolve("$hash.download").also { it.writeBytes(bytes) }
            val final = dir.resolve("$hash.gguf")
            val checked = verifyModelCandidate(partial, final, bytes.size.toLong(), hash, stamp = { null })
            val installed = verifyModelCandidate(final, final, bytes.size.toLong(), hash, stamp = { null })
            assertNull(checked.confirm(installed, published = true).cachePath)
            assertNull(installed.confirm(installed).cachePath)
            assertNull(benchmarkOwnershipAfterVerification(checked.stamp, installed.stamp, true, true))
            val changed = installed.copy(metadata = installed.metadata.copy(modifiedMs = 0L))
            assertThrows(IllegalStateException::class.java) { installed.confirm(changed) }
            final.writeBytes(ByteArray(bytes.size))
            assertThrows(IllegalArgumentException::class.java) {
                verifyModelCandidate(final, final, bytes.size.toLong(), hash, stamp = { null })
            }
        } finally { dir.deleteRecursively() }
    }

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

    @Test
    fun checksumAloneCannotGrantOwnershipToAChangedFile() {
        // Code 94 had no identity. Its stored path, size or modification
        // time can disagree even when the replacement has the same hash.
        for (changed in listOf(saved.copy(path = null), saved.copy(path = "/elsewhere/example.gguf"),
            saved.copy(size = 2048), saved.copy(modifiedMs = 100_001))) {
            assertNull(benchmarkReverificationClaim(null, original, saved, changed))
            assertNull(benchmarkReverificationClaim(original.identity, original, saved, changed))
        }
        for (invalid in listOf(saved.copy(path = null), saved.copy(modifiedMs = 0), saved.copy(size = -1))) {
            assertNull(benchmarkReverificationClaim(null, original, invalid, invalid))
        }
        assertNull(benchmarkReverificationClaim(original.identity, replaced, saved, saved))
        assertNull(benchmarkOwnershipAfterVerification(null, replaced, published = false, acquired = false))
        // Saving new readiness metadata or restoring the old path cannot
        // turn the durable retained marker into a legacy receipt.
        for (current in listOf(replaced, original)) {
            assertNull(benchmarkReverificationClaim("", current, saved, saved))
            assertFalse(benchmarkCanDeleteFile("", current.identity))
        }
    }

    @Test
    fun matchingCode94ExclusiveReceiptMigratesOnlyAfterUnchangedVerification() {
        val claim = benchmarkReverificationClaim(null, original, saved, saved)
        assertEquals(original, claim)
        assertEquals(original.identity, benchmarkOwnershipAfterVerification(claim, original, false, false))
        for (current in listOf(replaced, original.copy(changeTime = "100.12"), null)) {
            assertNull(benchmarkOwnershipAfterVerification(claim, current, false, false))
        }
    }

    @Test
    fun existingClaimMustMatchTheWholeFileAcrossVerification() {
        val claim = benchmarkReverificationClaim(original.identity, original, saved, saved)
        assertEquals(original, claim)
        assertEquals(original.identity, benchmarkOwnershipAfterVerification(claim, original, false, false))
        for (current in listOf(replaced, original.copy(changeTime = "100.12"), null)) {
            assertNull(benchmarkOwnershipAfterVerification(claim, current, false, false))
        }
    }

    @Test
    fun onlyAnOwnedPartialPublishedByThisTransferCanAcquireANewStamp() {
        val renamed = original.copy(changeTime = "101.0")
        val stamp = benchmarkOwnershipAfterVerification(original, renamed, published = true, acquired = true)
        assertEquals("8.42.1024.100.10.101.0", stamp)
        assertTrue(benchmarkCanDeleteFile(stamp, renamed.identity))
        assertFalse(benchmarkCanDeleteFile(stamp, replaced.identity))
        assertNull(benchmarkOwnershipAfterVerification(original, replaced, published = true, acquired = true))
        assertNull(benchmarkOwnershipAfterVerification(original, original, published = true, acquired = false))
        assertNull(benchmarkOwnershipAfterVerification(null, renamed, published = true, acquired = true))
        assertNull(benchmarkOwnershipAfterVerification(original, null, published = true, acquired = true))
        // Process loss can leave a download ID next to a pre-existing final.
        assertNull(benchmarkOwnershipAfterVerification(null, renamed, published = false, acquired = false))
    }
}
