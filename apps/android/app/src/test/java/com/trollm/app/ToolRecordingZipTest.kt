package com.trollm.app

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.security.MessageDigest
import java.util.zip.ZipInputStream
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import uniffi.trollm_uniffi.ToolRecordingExportEntry

class ToolRecordingZipTest {
    private fun digest(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256")
        .digest(bytes).joinToString("") { "%02x".format(it.toInt() and 255) }

    @Test
    fun verifiedMembersKeepExactBytesAndNames() {
        val expected = linkedMapOf(
            "events.jsonl" to "native journal\n".encodeToByteArray(),
            "tool-recording/7.artifact-0" to ByteArray(144_000) { (it % 251).toByte() },
        )
        val entries = expected.map { (name, bytes) -> ToolRecordingExportEntry(name, bytes.size.toULong(), digest(bytes)) }
        val output = ByteArrayOutputStream()
        writeToolRecordingZip(output, entries) { index, sink ->
            val bytes = expected.getValue(entries[index].name)
            for (offset in bytes.indices step 64 * 1024) {
                assertTrue(sink.writeChunk(bytes.copyOfRange(offset, minOf(offset + 64 * 1024, bytes.size))))
            }
        }
        val extracted = linkedMapOf<String, ByteArray>()
        ZipInputStream(ByteArrayInputStream(output.toByteArray())).use { zip ->
            while (true) {
                val entry = zip.nextEntry ?: break
                extracted[entry.name] = zip.readBytes()
            }
        }
        assertEquals(expected.keys, extracted.keys)
        expected.forEach { (name, bytes) -> assertArrayEquals(bytes, extracted.getValue(name)) }
    }

    @Test
    fun aTruncatedOrOversizedNativeChunkCannotProduceAnAcceptedZip() {
        val entries = listOf(ToolRecordingExportEntry("events.jsonl", 5uL, "a".repeat(64)))
        assertThrows(IllegalStateException::class.java) {
            writeToolRecordingZip(ByteArrayOutputStream(), entries) { _, sink ->
                assertTrue(sink.writeChunk(byteArrayOf(1, 2)))
            }
        }
        assertThrows(IllegalStateException::class.java) {
            writeToolRecordingZip(ByteArrayOutputStream(), entries) { _, sink ->
                check(sink.writeChunk(ByteArray(6)))
            }
        }
    }
    @Test
    fun sameSizeLastChunkTamperingNeverReachesDestinationAndDeletesStaging() {
        val original = ByteArray(64 * 1024 + 7) { (it % 251).toByte() }
        val entries = listOf(ToolRecordingExportEntry("events.jsonl", original.size.toULong(), digest(original)))
        val staged = File.createTempFile("recording-test-", ".part")
        var published = false
        assertThrows(IllegalStateException::class.java) {
            stageToolRecordingZip(staged, entries, stream = { _, sink ->
                assertTrue(sink.writeChunk(original.copyOfRange(0, 64 * 1024)))
                val last = original.copyOfRange(64 * 1024, original.size)
                last[last.lastIndex] = (last.last() + 1).toByte()
                assertTrue(sink.writeChunk(last))
            }, recheck = {}, publish = { published = true })
        }
        assertFalse(published)
        assertFalse(staged.exists())
    }

    @Test
    fun lateNativeFailureOrRecheckFailureDiscardsPrivateZip() {
        val original = "verified fixture".encodeToByteArray()
        val entries = listOf(ToolRecordingExportEntry("events.jsonl", original.size.toULong(), digest(original)))
        for (failWhileStreaming in listOf(true, false)) {
            val staged = File.createTempFile("recording-test-", ".part")
            var published = false
            assertThrows(IllegalStateException::class.java) {
                stageToolRecordingZip(staged, entries, stream = { _, sink ->
                    assertTrue(sink.writeChunk(original))
                    if (failWhileStreaming) error("native final verification failed")
                }, recheck = { error("recording changed after streaming") }, publish = { published = true })
            }
            assertFalse(published)
            assertFalse(staged.exists())
        }
    }

}
