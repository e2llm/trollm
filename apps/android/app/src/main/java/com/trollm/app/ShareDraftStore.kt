package com.trollm.app

import android.content.Context
import java.io.Closeable
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.nio.channels.FileChannel
import java.nio.channels.FileLock
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.StandardOpenOption.WRITE
import java.security.MessageDigest
import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

/** App-private copies of temporarily granted content. Run-owned files live elsewhere. */
internal object ShareDraftStore {
    private const val MAX_DRAFTS = 32
    private const val MANIFEST = "manifest.json"
    private const val LEASE = "lease"
    private val safeEntries = setOf(MANIFEST, "manifest.part", LEASE) +
        (0 until FlowSharing.MAX_FILE_ITEMS).map { "$it.bin" }
    private val active = mutableMapOf<String, LiveLease>()

    private class LiveLease(val channel: FileChannel, val lock: FileLock, var references: Int = 1)

    data class Item(val mimeType: String, val size: Long, val sha256: String) {
        fun json(): JSONObject = JSONObject().put("mimeType", mimeType)
            .put("sizeBytes", size).put("sha256", sha256)
    }

    data class Staged(val draft: ShareDraft, val lease: Closeable)

    private fun root(context: Context) = File(context.filesDir, "trollm/share-drafts")

    private fun directory(context: Context, id: String): File {
        require(RunIdentity.valid(id))
        return File(root(context), id)
    }

    private fun acquireOsLock(file: File): LiveLease? {
        if (!Files.isRegularFile(file.toPath(), NOFOLLOW_LINKS)) return null
        val channel = FileChannel.open(file.toPath(), WRITE, NOFOLLOW_LINKS)
        try {
            val lock = channel.tryLock()
            if (lock != null) return LiveLease(channel, lock)
        } catch (failure: Exception) {
            channel.close()
            throw failure
        }
        channel.close()
        return null
    }

    @Synchronized
    fun retain(context: Context, id: String): Closeable {
        val directory = directory(context, id)
        val root = root(context)
        require(Files.isDirectory(root.toPath(), NOFOLLOW_LINKS) &&
            Files.isDirectory(directory.toPath(), NOFOLLOW_LINKS)) { nativeString(R.string.shared_files_are_no_longer_available, english = "Shared files are no longer available.") }
        val current = active[id]
        if (current == null) {
            active[id] = requireNotNull(acquireOsLock(File(directory, LEASE))) {
                nativeString(R.string.shared_files_could_not_be_reserved, english = "Shared files could not be reserved.")
            }
        } else current.references++
        return Closeable { release(id) }
    }

    @Synchronized
    private fun release(id: String) {
        val current = active[id] ?: return
        current.references--
        if (current.references == 0) {
            active.remove(id)
            current.channel.close()
        }
    }

    @Synchronized
    private fun create(context: Context): Pair<String, Closeable> {
        val root = root(context)
        if (!root.exists()) root.mkdir()
        check(Files.isDirectory(root.toPath(), NOFOLLOW_LINKS))
        val count = Files.newDirectoryStream(root.toPath()).use { stream ->
            stream.iterator().asSequence().take(MAX_DRAFTS).count()
        }
        check(count < MAX_DRAFTS) { nativeString(R.string.shared_draft_storage_is_full_start_a, english = "Shared draft storage is full. Start a run to reclaim unused drafts.") }
        val id = UUID.randomUUID().toString()
        val directory = directory(context, id)
        check(directory.mkdir() && File(directory, LEASE).createNewFile())
        return id to retain(context, id)
    }

    /** Sweep only unlocked draft directories with the layout owned by this store. */
    fun sweepAbandoned(context: Context, protectedDraftId: String? = null) =
        sweepAbandoned(root(context), protectedDraftId)

    @Synchronized
    internal fun sweepAbandoned(draftRoot: File, protectedDraftId: String? = null) {
        val root = draftRoot.toPath()
        if (!Files.isDirectory(root, NOFOLLOW_LINKS)) return
        // A failed cleanup never loses an admitted run or blocks an unrelated start.
        runCatching {
            Files.newDirectoryStream(root).use { stream ->
                stream.iterator().asSequence().take(MAX_DRAFTS).forEach { directory ->
                    val id = directory.fileName.toString()
                    if (id == protectedDraftId || id in active || !RunIdentity.valid(id) ||
                        !Files.isDirectory(directory, NOFOLLOW_LINKS)) return@forEach
                    runCatching collect@{
                        val lock = acquireOsLock(directory.resolve(LEASE).toFile()) ?: return@collect
                        lock.channel.use {
                            Files.newDirectoryStream(directory).use { files ->
                                val entries = files.iterator().asSequence().take(safeEntries.size + 1).toList()
                                if (entries.any { path -> path.fileName.toString() !in safeEntries ||
                                            !Files.isRegularFile(path, NOFOLLOW_LINKS) }) return@collect
                                entries.filter { it.fileName.toString() != LEASE }.forEach { Files.delete(it) }
                                Files.delete(directory.resolve(LEASE))
                                Files.delete(directory)
                            }
                        }
                    }
                }
            }
        }
    }

    fun stage(context: Context, target: ShareTarget, incoming: IncomingShare.Files, installation: String): Staged {
        val (id, lease) = create(context)
        try {
            val directory = directory(context, id)
            var remaining = target.mapping.maxBytes
            val items = incoming.items.mapIndexed { index, item ->
                val asset = requireNotNull(context.contentResolver.openAssetFileDescriptor(item.uri, "r")) {
                    nativeString(R.string.the_sending_app_no_longer_grants_access, english = "The sending app no longer grants access to a shared file.")
                }
                asset.use {
                    val expected = asset.declaredLength
                    require(expected < 0 || expected in 1..remaining) { nativeString(R.string.a_shared_file_exceeds_the_flow_s, english = "A shared file exceeds the flow’s size limit.") }
                    val targetFile = File(directory, "$index.bin")
                    val copied = asset.createInputStream().use { input -> copy(input, targetFile, item.mime, remaining) }
                    require(expected < 0 || expected == copied.size) { nativeString(R.string.a_shared_file_was_incomplete, english = "A shared file was incomplete.") }
                    remaining -= copied.size
                    copied
                }
            }
            val manifest = JSONObject()
                .put("version", 1)
                .put("flowSha256", target.flow.sha256)
                .put("installationSha256", installation)
                .put("input", target.mapping.input)
                .put("items", JSONArray(items.map(Item::json)))
                .toString().toByteArray(Charsets.UTF_8)
            val temporary = File(directory, "manifest.part")
            FileOutputStream(temporary).use { output ->
                output.write(manifest)
                output.fd.sync()
            }
            check(temporary.renameTo(File(directory, MANIFEST))) { nativeString(R.string.could_not_save_the_shared_file_receipt, english = "Could not save the shared file receipt.") }
            val reference = MessageDigest.getInstance("SHA-256").digest(manifest).hex()
            return Staged(ShareDraft(target.mapping.input, reference, id, installation), lease)
        } catch (failure: Throwable) {
            lease.close()
            throw failure
        }
    }

    private fun copy(input: InputStream, file: File, mime: String, limit: Long): Item {
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(32 * 1024)
        var total = 0L
        FileOutputStream(file).use { output ->
            while (true) {
                if (Thread.currentThread().isInterrupted) throw InterruptedException(nativeString(R.string.shared_file_copy_cancelled, english = "Shared file copy cancelled."))
                val read = input.read(buffer, 0, minOf(buffer.size.toLong(), limit - total + 1).toInt())
                if (read < 0) break
                require(read > 0 && total + read <= limit) { nativeString(R.string.a_shared_file_exceeds_the_flow_s, english = "A shared file exceeds the flow’s size limit.") }
                total += read
                digest.update(buffer, 0, read)
                output.write(buffer, 0, read)
            }
            require(total > 0) { nativeString(R.string.a_shared_file_was_empty, english = "A shared file was empty.") }
            output.fd.sync()
        }
        return Item(mime, total, digest.digest().hex())
    }

    fun inspect(context: Context, draft: ShareDraft): List<Item> {
        val directory = directory(context, checkNotNull(draft.filesId))
        val manifest = File(directory, MANIFEST)
        require(Files.isRegularFile(manifest.toPath(), NOFOLLOW_LINKS) && manifest.length() in 1L..16_384L)
        val bytes = manifest.readBytes()
        require(MessageDigest.getInstance("SHA-256").digest(bytes).hex() == draft.value) { nativeString(R.string.shared_file_information_changed, english = "Shared file information changed.") }
        val items = JSONObject(bytes.toString(Charsets.UTF_8)).getJSONArray("items")
        require(items.length() in 1..FlowSharing.MAX_FILE_ITEMS)
        return (0 until items.length()).map { index ->
            val item = items.getJSONObject(index)
            Item(item.getString("mimeType"), item.getLong("sizeBytes"), item.getString("sha256"))
        }
    }

    private fun ByteArray.hex(): String = joinToString("") { "%02x".format(it.toInt() and 255) }
}
