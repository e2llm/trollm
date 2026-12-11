package com.trollm.app

import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import java.io.File
import java.io.OutputStream
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import uniffi.trollm_uniffi.ToolRecordingExportEntry
import uniffi.trollm_uniffi.ToolRecordingExportSink
import uniffi.trollm_uniffi.TrollmRuntime

/** Names and pins come only from the native Recording verifier. */
internal fun writeToolRecordingZip(
    output: OutputStream,
    entries: List<ToolRecordingExportEntry>,
    stream: (Int, ToolRecordingExportSink) -> Unit,
) {
    check(entries.firstOrNull()?.name == "events.jsonl" && entries.size <= 4097)
    ZipOutputStream(output.buffered()).use { zip ->
        entries.forEachIndexed { index, entry ->
            check(!Thread.currentThread().isInterrupted)
            zip.putNextEntry(ZipEntry(entry.name))
            var remaining = entry.byteCount
            stream(index, object : ToolRecordingExportSink {
                override fun writeChunk(chunk: ByteArray): Boolean {
                    if (Thread.currentThread().isInterrupted || chunk.isEmpty() ||
                        chunk.size > 64 * 1024 || chunk.size.toULong() > remaining) return false
                    return runCatching {
                        zip.write(chunk)
                        remaining -= chunk.size.toULong()
                    }.isSuccess
                }
            })
            check(remaining == 0uL)
            zip.closeEntry()
        }
    }
}

/** The completed ZIP stays app-private until all native pins pass again. */
internal object ToolRecordingZip {
    private const val MAX_ARCHIVE_BYTES = 164L * 1024 * 1024
    private val active = mutableSetOf<File>()

    private fun directory(context: Context) = File(context.cacheDir, "tool-recording-exports")

    @Synchronized
    fun sweep(context: Context) {
        val root = directory(context)
        if (!Files.isDirectory(root.toPath(), NOFOLLOW_LINKS)) return
        Files.newDirectoryStream(root.toPath(), "recording-*.part").use { entries ->
            entries.forEach { path ->
                if (Files.isRegularFile(path, NOFOLLOW_LINKS) && path.toFile() !in active) {
                    Files.deleteIfExists(path)
                }
            }
        }
    }

    @Synchronized
    private fun prepare(context: Context): File {
        val root = directory(context)
        if (!root.exists()) root.mkdir()
        check(Files.isDirectory(root.toPath(), NOFOLLOW_LINKS))
        sweep(context)
        check(active.isEmpty())
        return File.createTempFile("recording-", ".part", root).also { active.add(it) }
    }

    @Synchronized
    private fun discard(file: File) {
        active.remove(file)
        file.delete()
    }

    private fun validDestination(context: Context, uri: Uri): Boolean =
        uri.scheme == ContentResolver.SCHEME_CONTENT && DocumentsContract.isDocumentUri(context, uri)

    fun removeIncompleteDestination(context: Context, uri: Uri) {
        runCatching {
            if (!validDestination(context, uri)) return
            val removed = runCatching {
                DocumentsContract.deleteDocument(context.contentResolver, uri)
            }.getOrDefault(false)
            if (!removed) context.contentResolver.openOutputStream(uri, "wt")?.close()
        }
    }

    fun save(context: Context, runtime: TrollmRuntime, runId: String, journalSha256: String, uri: Uri) {
        require(validDestination(context, uri))
        var temporary: File? = null
        var complete = false
        try {
            val export = runtime.prepareToolRecordingExport(runId, journalSha256)
            val entries = export.entries()
            check(entries.firstOrNull()?.sha256 == journalSha256)
            val staged = prepare(context).also { temporary = it }
            staged.outputStream().use { output ->
                writeToolRecordingZip(output, entries) { index, sink -> export.streamEntry(index.toUInt(), sink) }
            }
            check(staged.length() in 1..MAX_ARCHIVE_BYTES)
            check(!Thread.currentThread().isInterrupted)
            checkNotNull(context.contentResolver.openOutputStream(uri, "wt")).use { output ->
                staged.inputStream().use { input ->
                    val buffer = ByteArray(64 * 1024)
                    var remaining = staged.length()
                    while (remaining > 0) {
                        check(!Thread.currentThread().isInterrupted)
                        val read = input.read(buffer, 0, minOf(remaining, buffer.size.toLong()).toInt())
                        check(read > 0)
                        output.write(buffer, 0, read)
                        remaining -= read
                    }
                    check(input.read() == -1)
                }
            }
            complete = true
        } finally {
            temporary?.let(::discard)
            if (!complete) removeIncompleteDestination(context, uri)
        }
    }
}
