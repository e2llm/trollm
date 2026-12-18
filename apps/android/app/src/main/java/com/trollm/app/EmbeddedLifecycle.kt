package com.trollm.app

import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** A platform provider can fail at construction or during configuration. Dispose
 * any resource that was created before reporting the contained failure. */
internal fun <T : Any> prepareEmbeddedResource(create: () -> T, prepare: (T) -> Unit,
    dispose: (T) -> Unit, failed: () -> Unit): T? {
    var resource: T? = null
    return try {
        val created = create()
        resource = created
        prepare(created)
        created
    } catch (_: Throwable) {
        resource?.let { runCatching { dispose(it) } }
        failed()
        null
    }
}

/** Native review handles have one owning view. Cancel through the supplied
 * asynchronous cleanup dispatcher, even when a native review returns late. */
internal class EmbeddedApprovalOwner(private val deferCancel: (String) -> Unit) {
    private val live = AtomicBoolean(true)
    private val handle = AtomicReference<String?>(null)
    val active get() = live.get()

    fun adopt(candidate: String): Boolean {
        if (!active || !handle.compareAndSet(null, candidate)) {
            deferCancel(candidate)
            return false
        }
        if (!active) {
            cancel()
            return false
        }
        return true
    }
    fun cancel() { handle.getAndSet(null)?.let(deferCancel) }
    fun confirmed(candidate: String) { handle.compareAndSet(candidate, null) }
    fun close() { live.set(false); cancel() }
}
