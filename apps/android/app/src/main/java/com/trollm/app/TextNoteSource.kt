package com.trollm.app

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.CancellationSignal
import android.os.ParcelFileDescriptor
import android.os.Process
import android.provider.OpenableColumns
import java.io.Closeable
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.CoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.isActive

/** Only open the exact content grant the person chose. Recheck just before consuming it. */
internal fun requireSharedRead(context: Context, uri: Uri, request: CoroutineContext) {
    require(uri.scheme == "content" && uri.encodedAuthority?.matches(Regex("[A-Za-z0-9_.-]{1,200}")) == true)
    val authority = checkNotNull(uri.authority)
    request.ensureActive()
    val provider = context.packageManager.resolveContentProvider(authority, PackageManager.ComponentInfoFlags.of(0))
    require(provider?.applicationInfo?.uid != Process.myUid() && !authority.startsWith(context.packageName + "."))
    request.ensureActive()
    require(context.checkUriPermission(uri, Process.myPid(), Process.myUid(),
        Intent.FLAG_GRANT_READ_URI_PERMISSION) == PackageManager.PERMISSION_GRANTED)
}

internal suspend fun readSelectedNote(context: Context, uri: Uri, target: ShareTarget): String {
    val cancel = CancellationSignal()
    val open = AtomicReference<Closeable?>()
    return sharedProviderReads.read(onCancel = {
        runCatching { cancel.cancel() }
        runCatching { open.getAndSet(null)?.close() }
    }) { request ->
        requireSharedRead(context, uri, request)
        val resolver = context.contentResolver
        request.ensureActive()
        val mime = normalizedMime(resolver.getType(uri))
        val projection = arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE)
        request.ensureActive()
        val declared = checkNotNull(resolver.query(uri, projection, null, null, null, cancel)).use { cursor ->
            request.ensureActive()
            check(cursor.moveToFirst())
            request.ensureActive()
            val name = cursor.getString(cursor.getColumnIndexOrThrow(OpenableColumns.DISPLAY_NAME))
            if (!isPlainNote(name, mime)) throw NoteReadException(NoteProblem.FORMAT)
            val column = cursor.getColumnIndex(OpenableColumns.SIZE)
            if (column == -1 || cursor.isNull(column)) null else cursor.getLong(column)
        }
        // Read the actual stream through EOF. Metadata alone can never admit a file.
        request.ensureActive()
        val descriptor = checkNotNull(resolver.openFileDescriptor(uri, "r", cancel))
        try {
            ParcelFileDescriptor.AutoCloseInputStream(descriptor).use { input ->
                open.set(input)
                target.setup.readNote(input, target.mapping, declared) { !request.isActive }
            }
        } finally {
            open.set(null)
        }
    } ?: throw NoteReadException(NoteProblem.ACCESS)
}
