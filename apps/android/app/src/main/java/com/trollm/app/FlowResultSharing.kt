package com.trollm.app

import android.content.ClipData
import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import android.system.Os
import android.system.OsConstants
import android.webkit.MimeTypeMap
import java.io.File
import java.io.FileNotFoundException

internal fun openFlowResultChooser(context: Context, runId: String, result: ShareSend) {
    val artifact = requireNotNull(result.artifact)
    val uri = Uri.Builder().scheme("content").authority(context.packageName + ".flow-results")
        .appendPath(runId).appendPath(artifact).appendPath(result.mimeType).build()
    val offer = Intent(Intent.ACTION_SEND).setType(result.mimeType).putExtra(Intent.EXTRA_STREAM, uri)
        .apply {
            clipData = ClipData.newUri(context.contentResolver, artifact, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
    context.startActivity(Intent.createChooser(offer, "Share result"))
}

/** Exposes exactly one declared artifact to a recipient holding the system URI grant. */
class FlowResultProvider : ContentProvider() {
    private data class Address(val runId: String, val name: String, val mime: String) {
        val suffix: String get() = if (name == "shared-original") "bin" else "json"
        val displayName: String get() = name + "." +
            (MimeTypeMap.getSingleton().getExtensionFromMimeType(mime) ?: suffix)
    }

    override fun onCreate() = true

    private fun decode(uri: Uri): Address {
        val path = uri.pathSegments
        if (path.size != 3 || !RunIdentity.valid(path[0]) ||
            !path[1].matches(Regex("[A-Za-z0-9][A-Za-z0-9_-]{0,63}")) || !ShareMime.concrete(path[2])) {
            throw FileNotFoundException("Invalid flow result address.")
        }
        return Address(path[0], path[1], path[2])
    }

    override fun getType(uri: Uri): String? = runCatching { decode(uri).mime }.getOrNull()

    override fun query(
        uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?,
        sortOrder: String?,
    ): Cursor {
        val address = decode(uri)
        val columns = (projection?.toList() ?: listOf(OpenableColumns.DISPLAY_NAME)).filter {
            it == OpenableColumns.DISPLAY_NAME || it == OpenableColumns.SIZE
        }
        val bytes = read(address)
        return MatrixCursor(columns.toTypedArray(), 1).apply {
            addRow(columns.map { if (it == OpenableColumns.SIZE) bytes.size.toLong() else address.displayName })
        }
    }

    private fun read(address: Address): ByteArray = runCatching {
        RuntimeHolder.get(checkNotNull(context)).readShareArtifact(address.runId, address.name, address.mime)
    }.getOrElse { throw FileNotFoundException("The declared result is unavailable.") }

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw FileNotFoundException("Flow results are read only.")
        val address = decode(uri)
        read(address)
        val base = checkNotNull(context).filesDir
        val resolved = File(base, "trollm/runs/${address.runId}/artifacts/${address.name}.${address.suffix}")
        return runCatching {
            val descriptor = Os.open(resolved.path, OsConstants.O_RDONLY or OsConstants.O_NOFOLLOW, 0)
            try { ParcelFileDescriptor.dup(descriptor) } finally { Os.close(descriptor) }
        }.getOrElse { throw FileNotFoundException("The verified flow result file is unavailable.") }
    }

    override fun insert(uri: Uri, values: ContentValues?): Uri? = throw UnsupportedOperationException()
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?): Int =
        throw UnsupportedOperationException()
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int =
        throw UnsupportedOperationException()
}
