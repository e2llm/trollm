package com.trollm.app

import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.nio.file.attribute.BasicFileAttributes
import java.security.MessageDigest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class ModelFilesTest {
    private fun sha(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes)
        .joinToString("") { "%02x".format(it.toInt() and 255) }

    private fun identity(file: File) =
        Files.readAttributes(file.toPath(), BasicFileAttributes::class.java).fileKey()?.toString()

    private fun withDirectory(test: (File) -> Unit) {
        val directory = Files.createTempDirectory("trollm-model-test").toFile()
        try { test(directory) } finally { directory.deleteRecursively() }
    }

    private fun rejects(block: () -> Unit) {
        try { block(); fail("Expected validation to reject the input") }
        catch (_: IllegalArgumentException) { }
        catch (_: IllegalStateException) { }
    }

    @Test fun selectedDocumentRequiresMatchingGgufAndPreservesPriorFile() = withDirectory { directory ->
        val good = "GGUFsynthetic-bytes".toByteArray()
        val digest = sha(good)
        val final = ModelFiles.importVerified(directory, good.inputStream(), good.size.toLong(), digest)
        org.junit.Assert.assertArrayEquals(good, final.readBytes())
        for (bad in listOf("invalid".toByteArray(), good + 1.toByte(), "GGUFchanged-content".toByteArray())) {
            rejects { ModelFiles.importVerified(directory, bad.inputStream(), good.size.toLong(), digest) }
            org.junit.Assert.assertArrayEquals(good, final.readBytes())
        }
        final.writeText("damaged")
        ModelFiles.importVerified(directory, good.inputStream(), good.size.toLong(), digest)
        org.junit.Assert.assertArrayEquals(good, final.readBytes())
        assertFalse(File(directory, ".trollm-local-model.partial").exists())
    }

    @Test fun orphanCleanupRecognizesOnlyUntrackedOwnedHashPartials() = withDirectory { directory ->
        val partial = File(directory, "${"a".repeat(64)}.download")
        assertTrue(ModelFiles.isUntrackedPartial(7, setOf(8), partial.toURI().toString(), directory))
        assertFalse(ModelFiles.isUntrackedPartial(7, setOf(7), partial.toURI().toString(), directory))
        assertFalse(ModelFiles.isUntrackedPartial(7, emptySet(), null, directory))
        assertFalse(ModelFiles.isUntrackedPartial(7, emptySet(), "content://downloads/7", directory))
        for (name in listOf("${"a".repeat(64)}.gguf", "coder.gguf", "model.download", "${"A".repeat(64)}.download")) {
            assertFalse(ModelFiles.isUntrackedPartial(7, emptySet(), File(directory, name).toURI().toString(), directory))
        }
        val outside = File(directory.parentFile, partial.name)
        assertFalse(ModelFiles.isUntrackedPartial(7, emptySet(), outside.toURI().toString(), directory))
        assertFalse(ModelFiles.isUntrackedPartial(7, emptySet(), "file://other-host${partial.absolutePath}", directory))
    }

    @Test fun verifiesBytesAndRejectsWrongSizeAndHash() = withDirectory { directory ->
        val bytes = ByteArray(200_000) { (it % 251).toByte() }
        val file = File(directory, "model.download").also { it.writeBytes(bytes) }
        ModelFiles.verify(file, bytes.size.toLong(), sha(bytes))
        rejects { ModelFiles.verify(file, bytes.size.toLong() - 1, sha(bytes)) }
        rejects { ModelFiles.verify(file, bytes.size.toLong(), "0".repeat(64)) }
        rejects { ModelFiles.verify(File(directory, "missing"), bytes.size.toLong(), sha(bytes)) }
        rejects { ModelFiles.verify(file, bytes.size.toLong(), "../invalid") }
    }

    @Test fun cancellationStopsStreamingAndLeavesOriginalUntouched() = withDirectory { directory ->
        val bytes = ByteArray(200_000) { 1 }
        val partial = File(directory, "model.download").also { it.writeBytes(bytes) }
        var checks = 0
        try {
            ModelFiles.verify(partial, bytes.size.toLong(), sha(bytes)) {
                if (++checks == 2) throw InterruptedException("cancelled")
            }
            fail("Expected cancellation")
        } catch (_: InterruptedException) { }
        assertEquals(2, checks)
        assertEquals(bytes.size.toLong(), partial.length())
        assertFalse(File(directory, "model.gguf").exists())
    }

    @Test fun atomicPublicationMovesWithoutRetainingSecondCopy() = withDirectory { directory ->
        val partial = File(directory, "model.download").also { it.writeText("verified") }
        val final = File(directory, "model.gguf")
        ModelFiles.publish(partial, final)
        assertFalse(partial.exists())
        assertEquals("verified", final.readText())
    }

    @Test fun explicitRetryRepairsOnlyCorruptOwnedFinalAndAdoptsValidBytes() = withDirectory { directory ->
        val bytes = "verified model".toByteArray()
        val hash = sha(bytes)
        val final = File(directory, "$hash.gguf").also { it.writeBytes(bytes) }
        val legacy = File(directory, "coder.gguf").also { it.writeText("legacy untouched") }
        assertEquals(final, ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, ::identity))
        assertTrue(final.exists())
        final.writeBytes(ByteArray(bytes.size))
        val rejectedModified = Files.getLastModifiedTime(final.toPath())
        assertEquals(null, ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, ::identity))
        assertFalse(final.exists())
        assertEquals("legacy untouched", legacy.readText())
        // A valid replacement may even have the rejected size and mtime.
        final.writeBytes(bytes)
        Files.setLastModifiedTime(final.toPath(), rejectedModified)
        assertEquals(final, ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, ::identity))
        assertTrue(final.exists())
        final.writeText("another corrupt model")
        assertEquals(null, ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, ::identity))
        assertFalse(final.exists())
        assertTrue(legacy.exists())
    }

    @Test fun retryCannotDeleteOrAdoptAReplacementDuringTheHashCheck() = withDirectory { directory ->
        val bytes = "verified model".toByteArray()
        val hash = sha(bytes)
        val final = File(directory, "$hash.gguf")
        val other = File(directory, "replacement")
        for (validOriginal in listOf(true, false)) {
            val bad = ByteArray(bytes.size)
            final.writeBytes(if (validOriginal) bytes else bad)
            val replacement = if (validOriginal) bad else bytes
            other.writeBytes(replacement)
            Files.setLastModifiedTime(other.toPath(), Files.getLastModifiedTime(final.toPath()))
            assertThrows(IllegalStateException::class.java) {
                ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, ::identity) {
                    if (other.exists()) Files.move(other.toPath(), final.toPath(), StandardCopyOption.REPLACE_EXISTING)
                }
            }
            assertTrue(final.readBytes().contentEquals(replacement))
        }
    }

    @Test fun retryWithoutAnIdentityCanUseVerifiedBytesButCannotDelete() = withDirectory { directory ->
        val bytes = "verified model".toByteArray()
        val hash = sha(bytes)
        val final = File(directory, "$hash.gguf").also { it.writeBytes(bytes) }
        assertEquals(final, ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, { null }))
        final.writeBytes(ByteArray(bytes.size))
        assertThrows(IllegalStateException::class.java) {
            ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, { null })
        }
        assertTrue(final.exists())
    }

    @Test fun retryHonoursCancellationBeforeRemovingAWrongSizeFile() = withDirectory { directory ->
        val bytes = "verified model".toByteArray()
        val hash = sha(bytes)
        val final = File(directory, "$hash.gguf").also { it.writeText("wrong size") }
        assertThrows(InterruptedException::class.java) {
            ModelFiles.repairFinal(directory, bytes.size.toLong(), hash, ::identity) { throw InterruptedException() }
        }
        assertEquals("wrong size", final.readText())
    }

    @Test fun publicationRefusesExistingFinalAndDifferentDirectory() = withDirectory { directory ->
        val partial = File(directory, "model.download").also { it.writeText("new") }
        val final = File(directory, "model.gguf").also { it.writeText("existing") }
        rejects { ModelFiles.publish(partial, final) }
        assertEquals("existing", final.readText())
        assertTrue(partial.exists())
        val other = File(directory, "other").also { it.mkdir() }
        rejects { ModelFiles.publish(partial, File(other, "model.gguf")) }
        assertTrue(partial.exists())
    }
}
