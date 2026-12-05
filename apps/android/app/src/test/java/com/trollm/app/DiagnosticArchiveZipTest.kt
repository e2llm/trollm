package com.trollm.app

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.util.zip.ZipInputStream
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Test

class DiagnosticArchiveZipTest {
    private val name = "receipts-001.jsonl"
    private val body = "{\"seq\":1}\n"

    private fun manifest(file: String = name): String {
        val part = JSONObject().put("file", file).put("bytes", body.length).put("sha256", DiagnosticArchiveZip.fingerprint(body))
        return JSONObject().put("format", "trollm.android-segmented-diagnostic.v1")
            .put("runId", "run").put("workerId", "worker")
            .put("streams", JSONObject().put("receipts", JSONObject().put("parts", JSONArray().put(part)))).toString()
    }

    private fun entries(output: ByteArrayOutputStream): Map<String, String> {
        val files = linkedMapOf<String, String>()
        ZipInputStream(ByteArrayInputStream(output.toByteArray())).use { zip ->
            while (true) {
                val entry = zip.nextEntry ?: break
                files[entry.name] = zip.readBytes().toString(Charsets.UTF_8)
            }
        }
        return files
    }

    @Test fun streamsTheReviewedPartAndWritesTheManifestLast() {
        val expected = manifest()
        val output = ByteArrayOutputStream()
        DiagnosticArchiveZip.write(output, "run", "worker", DiagnosticArchiveZip.fingerprint(expected), { expected }) { body }
        val files = entries(output)
        assertEquals(listOf(name, "manifest.json"), files.keys.toList())
        assertEquals(body, files[name])
        assertEquals(expected, files["manifest.json"])
    }

    @Test fun corruptedOrChangedFilesNeverPublishAManifest() {
        val expected = manifest()
        val output = ByteArrayOutputStream()
        var reads = 0
        assertThrows(IllegalArgumentException::class.java) {
            DiagnosticArchiveZip.write(output, "run", "worker", DiagnosticArchiveZip.fingerprint(expected),
                { if (reads++ == 0) expected else manifest("changed") }) { body }
        }
        assertFalse(entries(output).containsKey("manifest.json"))
        assertThrows(IllegalArgumentException::class.java) {
            DiagnosticArchiveZip.write(ByteArrayOutputStream(), "run", "worker",
                DiagnosticArchiveZip.fingerprint(expected), { expected }) { "changed\n" }
        }
        val wrongName = manifest("../receipt.jsonl")
        assertThrows(IllegalArgumentException::class.java) {
            DiagnosticArchiveZip.write(ByteArrayOutputStream(), "run", "worker",
                DiagnosticArchiveZip.fingerprint(wrongName), { wrongName }) { body }
        }
    }
}
