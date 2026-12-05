package com.trollm.app

import java.io.OutputStream
import java.security.MessageDigest
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import org.json.JSONObject

/** Export one reviewed worker without holding a full archive in memory. */
internal object DiagnosticArchiveZip {
    private const val PART_LIMIT = 256 * 1024
    private const val WORKER_LIMIT = 64L * 1024 * 1024

    fun fingerprint(text: String): String = sha256(text.toByteArray(Charsets.UTF_8))

    private fun sha256(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    fun write(
        output: OutputStream,
        runId: String,
        workerId: String,
        reviewedSha256: String,
        readManifest: () -> String,
        readPart: (String) -> String,
    ) {
        val manifest = readManifest()
        val bytes = manifest.toByteArray(Charsets.UTF_8)
        require(bytes.size in 1..PART_LIMIT && sha256(bytes) == reviewedSha256) { "Reviewed manifest changed." }
        val meta = JSONObject(manifest)
        require(meta.getString("format") == "trollm.android-segmented-diagnostic.v1" &&
            meta.getString("runId") == runId && meta.getString("workerId") == workerId)
        val streams = meta.getJSONObject("streams")
        var total = 0L
        ZipOutputStream(output.buffered()).use { zip ->
            for (stream in streams.keys().asSequence().sorted()) {
                require(stream in setOf("receipts", "requests", "main", "proxy"))
                val parts = streams.getJSONObject(stream).getJSONArray("parts")
                require(parts.length() <= 257)
                for (index in 0 until parts.length()) {
                    val part = parts.getJSONObject(index)
                    val name = part.getString("file")
                    require(name == "$stream-${(index + 1).toString().padStart(3, '0')}.jsonl")
                    val size = part.getInt("bytes")
                    require(size in 1..PART_LIMIT && total + size <= WORKER_LIMIT)
                    val data = readPart(name).toByteArray(Charsets.UTF_8)
                    require(data.size == size && sha256(data) == part.getString("sha256")) { "Reviewed part changed." }
                    zip.putNextEntry(ZipEntry(name).apply { time = 0L })
                    zip.write(data)
                    zip.closeEntry()
                    total += size
                }
            }
            // An interrupted or changed export never gains a manifest attesting to missing parts.
            require(readManifest() == manifest) { "Reviewed manifest changed." }
            zip.putNextEntry(ZipEntry("manifest.json").apply { time = 0L })
            zip.write(bytes)
            zip.closeEntry()
        }
    }
}
