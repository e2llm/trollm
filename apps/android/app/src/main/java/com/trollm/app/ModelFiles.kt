package com.trollm.app

import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.net.URI
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest

/** Only failed size and checksum checks identify corrupt model contents. */
internal class ModelContentMismatch(message: String) : IllegalArgumentException(message)

/** File operations have no Android dependency and never buffer model weights. */
object ModelFiles {
    /** Explicit retry may repair only this store's exact hash-named final.
     * A cached rejection may belong to a different file with the same
     * size and mtime. Check the contents and identity again on every retry. */
    fun repairFinal(
        directory: File,
        sizeBytes: Long,
        sha256: String,
        identity: (File) -> String?,
        checkCancelled: () -> Unit = {},
    ): File? {
        require(Regex("[a-f0-9]{64}").matches(sha256) && sizeBytes > 0) { "Invalid model identity." }
        val final = File(directory, "$sha256.gguf")
        if (!final.exists()) return null
        require(final.isFile && final.canonicalFile.parentFile == directory.canonicalFile &&
            final.canonicalFile.name == final.name) { "Model repair must stay within its download store." }
        val before = identity(final)
        try {
            verify(final, sizeBytes, sha256, checkCancelled)
        } catch (_: ModelContentMismatch) {
            checkCancelled()
            check(!before.isNullOrBlank() && before == identity(final)) { "Cannot identify the rejected model." }
            check(final.delete()) { "Could not remove the corrupt downloaded model." }
            return null
        }
        check(before == identity(final)) { "Model changed during verification." }
        return final
    }

    /** A DownloadManager row is disposable only with an exact owned partial path. */
    fun isUntrackedPartial(id: Long, trackedIds: Set<Long>, localUri: String?, directory: File): Boolean {
        if (id in trackedIds || localUri == null) return false
        return try {
            val uri = URI(localUri)
            if (uri.scheme != "file" || uri.rawAuthority != null || uri.rawQuery != null || uri.rawFragment != null) return false
            val destination = File(uri)
            val partialName = Regex("[a-f0-9]{64}\\.download")
            if (!partialName.matches(destination.name)) return false
            val file = destination.canonicalFile
            file.parentFile == directory.canonicalFile && partialName.matches(file.name)
        } catch (_: Exception) { false }
    }

    fun verify(file: File, sizeBytes: Long, sha256: String, checkCancelled: () -> Unit = {}) {
        require(sizeBytes > 0 && Regex("[a-f0-9]{64}").matches(sha256)) { "Invalid model identity." }
        check(file.isFile) { "Model file is unavailable." }
        // File.length() also returns zero on I/O errors. An unreadable
        // length must never authorize deletion on retry.
        if (Files.size(file.toPath()) != sizeBytes) throw ModelContentMismatch("Model size does not match the expected download.")
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().buffered().use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                checkCancelled()
                val count = input.read(buffer)
                if (count < 0) break
                digest.update(buffer, 0, count)
            }
        }
        val actual = digest.digest().joinToString("") { "%02x".format(it.toInt() and 255) }
        if (actual != sha256) throw ModelContentMismatch("Model checksum does not match. Retry the download.")
    }

    /** The coordinator serializes imports and downloads into this application-owned store. */
    fun importVerified(
        directory: File, input: InputStream, sizeBytes: Long, sha256: String,
        checkCancelled: () -> Unit = {},
    ): File {
        require(directory.isDirectory && sizeBytes >= 4 && Regex("[a-f0-9]{64}").matches(sha256)) { "Invalid model identity." }
        val destination = File(directory, "$sha256.gguf")
        val staging = File(directory, ".trollm-local-model.partial")
        for (file in listOf(staging, destination)) {
            require(file.canonicalFile == File(directory.canonicalFile, file.name)) { "Unsafe model storage." }
        }
        if (staging.exists()) check(staging.isFile && staging.delete()) { "Cannot reclaim the incomplete model import." }
        check(staging.createNewFile()) { "Cannot reserve model import storage." }
        try {
            val hash = MessageDigest.getInstance("SHA-256")
            val header = ByteArray(4)
            var written = 0L
            FileOutputStream(staging).use { out ->
                val buffer = ByteArray(256 * 1024)
                while (true) {
                    checkCancelled()
                    val count = input.read(buffer)
                    if (count < 0) break
                    require(count > 0 && count.toLong() <= sizeBytes - written) { "Selected file exceeds the expected size." }
                    if (written < header.size) {
                        buffer.copyInto(header, written.toInt(), 0, minOf(count, header.size - written.toInt()))
                    }
                    out.write(buffer, 0, count)
                    hash.update(buffer, 0, count)
                    written += count
                }
                require(written == sizeBytes && header.contentEquals(byteArrayOf(71, 71, 85, 70))) { "Selected file is not the expected GGUF." }
                val actual = hash.digest().joinToString("") { "%02x".format(it.toInt() and 255) }
                require(actual == sha256) { "Selected GGUF checksum differs from the installed flow." }
                out.fd.sync()
            }
            checkCancelled()
            // A completed, verified replacement may repair an old corrupt file.
            // A rejected or interrupted import cannot damage the existing model.
            Files.move(staging.toPath(), destination.toPath(), StandardCopyOption.ATOMIC_MOVE,
                StandardCopyOption.REPLACE_EXISTING)
            return destination
        } finally {
            staging.delete()
        }
    }

    fun publish(partial: File, destination: File) {
        require(partial.canonicalFile.parentFile == destination.canonicalFile.parentFile) { "Model installation must remain on one filesystem." }
        check(!destination.exists()) { "A model already exists at the installation path." }
        Files.move(partial.toPath(), destination.toPath(), StandardCopyOption.ATOMIC_MOVE)
    }
}
