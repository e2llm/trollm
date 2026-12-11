package com.trollm.app

import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.provider.Settings
import androidx.core.content.FileProvider
import java.io.File
import java.io.FileNotFoundException
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.util.UUID

internal object RunTemporaryStorage {
    fun sweep(context: Context, protectedDraftId: String? = null) {
        runCatching { ShareDraftStore.sweepAbandoned(context, protectedDraftId) }
        runCatching { TimedDiagnosticShares.sweep(context) }
        runCatching { ToolRecordingZip.sweep(context) }
    }
}

internal object TimedDiagnosticShares {
    const val URI_ROOT = "diagnostic_share"
    const val LIFETIME_MS = 60 * 60 * 1000L
    private const val MAX_FILES = 16
    private const val MAX_BYTES = 16 * 1024 * 1024
    private val filename = Regex("share-(-1|[0-9]{1,10})-([0-9]{1,16})-([a-f0-9-]{36})\\.json")

    data class Time(val bootCount: Int, val elapsedMs: Long)

    private fun now(context: Context) = Time(
        runCatching { Settings.Global.getInt(context.contentResolver, Settings.Global.BOOT_COUNT, -1) }
            .getOrDefault(-1),
        SystemClock.elapsedRealtime(),
    )

    private fun directory(context: Context) = File(context.filesDir, "trollm/diagnostic-shares")

    private fun issued(name: String): Time? {
        val match = filename.matchEntire(name) ?: return null
        val bootCount = match.groupValues[1].toIntOrNull() ?: return null
        val elapsedMs = match.groupValues[2].toLongOrNull() ?: return null
        if (!RunIdentity.valid(match.groupValues[3])) return null
        return Time(bootCount, elapsedMs)
    }

    private fun expired(issued: Time, now: Time): Boolean =
        (issued.bootCount >= 0 && now.bootCount >= 0 && issued.bootCount != now.bootCount) ||
            now.elapsedMs < issued.elapsedMs || now.elapsedMs - issued.elapsedMs >= LIFETIME_MS

    @Synchronized
    fun shareIntent(context: Context, bytes: ByteArray, title: String): Intent {
        check(bytes.size <= MAX_BYTES)
        val root = directory(context)
        if (!root.exists()) root.mkdir()
        check(Files.isDirectory(root.toPath(), NOFOLLOW_LINKS))
        val at = now(context)
        sweep(root, at)
        check(Files.newDirectoryStream(root.toPath()).use { entries ->
            entries.iterator().asSequence().take(MAX_FILES).count() < MAX_FILES
        }) { "Diagnostic share storage is full." }
        val final = File(root, "share-${at.bootCount}-${at.elapsedMs}-${UUID.randomUUID()}.json")
        val partial = File(root, final.name + ".part")
        try {
            check(partial.createNewFile())
            FileOutputStream(partial).use { output ->
                output.write(bytes)
                output.fd.sync()
            }
            check(partial.renameTo(final))
        } finally {
            partial.delete()
        }
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.diagnostics", final)
        val share = Intent(Intent.ACTION_SEND).apply {
            type = "application/json"
            putExtra(Intent.EXTRA_STREAM, uri)
            clipData = ClipData.newRawUri("trollm diagnostic", uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        return Intent.createChooser(share, title)
    }

    @Synchronized
    fun requireLive(context: Context, uri: Uri) {
        val segments = uri.pathSegments
        if (segments.firstOrNull() != URI_ROOT) return // Keep pre-upgrade FileProvider grants usable.
        val name = segments.takeIf { it.size == 2 }?.lastOrNull()
        if (name == null || issued(name) == null || !validAt(File(directory(context), name), now(context))) {
            throw FileNotFoundException("Diagnostic share expired. Share a new copy or use Save.")
        }
    }

    fun validAt(file: File, at: Time): Boolean {
        val stamp = issued(file.name) ?: return false
        return !expired(stamp, at) && Files.isRegularFile(file.toPath(), NOFOLLOW_LINKS) &&
            file.length() <= MAX_BYTES
    }

    fun sweep(context: Context) = sweep(directory(context), now(context))

    @Synchronized
    internal fun sweep(root: File, at: Time) {
        if (!Files.isDirectory(root.toPath(), NOFOLLOW_LINKS)) return
        runCatching {
            Files.newDirectoryStream(root.toPath()).use { entries ->
                entries.iterator().asSequence().take(MAX_FILES * 2).forEach { path ->
                    val stamp = issued(path.fileName.toString().removeSuffix(".part")) ?: return@forEach
                    if (expired(stamp, at) && Files.isRegularFile(path, NOFOLLOW_LINKS)) {
                        runCatching { Files.deleteIfExists(path) }
                    }
                }
            }
        }
    }
}

/** App-side expiry applies to new opens. A descriptor already accepted stays readable. */
class DiagnosticShareProvider : FileProvider() {
    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw FileNotFoundException("Diagnostic shares are read only.")
        TimedDiagnosticShares.requireLive(checkNotNull(context), uri)
        return super.openFile(uri, mode) ?: throw FileNotFoundException("Diagnostic share is unavailable.")
    }
}
