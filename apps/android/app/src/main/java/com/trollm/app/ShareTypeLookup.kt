package com.trollm.app

import java.util.concurrent.Executor
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.Semaphore
import java.util.concurrent.atomic.AtomicInteger
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.resume
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.asExecutor
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull

private const val PROVIDER_TIMEOUT_MS = 30_000L

// Initial URI checks and selected notes from either entry point share this process-wide limit.
internal val sharedProviderReads = ProviderReadLimit()

/** Bound the initial file-type lookup as a single batch. */
internal class ShareTypeLookup(private val batches: ProviderReadLimit) {
    constructor(
        timeoutMillis: Long = PROVIDER_TIMEOUT_MS,
        worker: Executor = Dispatchers.IO.asExecutor(),
    ) : this(ProviderReadLimit(timeoutMillis, worker))

    suspend fun <U, T> resolve(uris: List<U>, read: (U) -> T): List<T>? =
        resolveChecked(uris) { uri, _ -> read(uri) }

    suspend fun <U, T> resolveChecked(uris: List<U>, read: (U, CoroutineContext) -> T): List<T>? =
        batches.read { request ->
            try {
                uris.map { uri ->
                    request.ensureActive()
                    read(uri, request)
                }
            } catch (_: Exception) {
                null
            }
        }
}

/** A provider may keep working after the UI deadline. Release its slot only
 * when both the blocking call and any asynchronous cleanup have finished.
 */
internal class ProviderReadLimit(
    private val timeoutMillis: Long = PROVIDER_TIMEOUT_MS,
    private val worker: Executor = Dispatchers.IO.asExecutor(),
) {
    private val slots = Semaphore(2)

    private inner class Slot {
        private val owners = AtomicInteger(1)

        fun finish() {
            if (owners.decrementAndGet() == 0) slots.release()
        }

        fun cancel(cleanup: () -> Unit) {
            // Race the worker's finish. If it has already closed everything,
            // there is no cancellation work left to schedule.
            if (!owners.compareAndSet(1, 2)) return
            try {
                worker.execute {
                    try { cleanup() } finally { finish() }
                }
            } catch (_: RejectedExecutionException) {
                finish()
            }
        }
    }

    suspend fun <T> read(
        onCancel: (() -> Unit)? = null,
        block: (CoroutineContext) -> T,
    ): T? = withTimeoutOrNull(timeoutMillis) {
        val request = currentCoroutineContext()
        suspendCancellableCoroutine<T?> { result ->
            if (!result.isActive) return@suspendCancellableCoroutine
            if (!slots.tryAcquire()) {
                result.resume(null)
                return@suspendCancellableCoroutine
            }
            val slot = Slot()
            try {
                worker.execute {
                    val answer = try {
                        if (!result.isActive) return@execute
                        if (onCancel != null) result.invokeOnCancellation { slot.cancel(onCancel) }
                        runCatching {
                            request.ensureActive()
                            block(request)
                        }
                    } finally {
                        slot.finish()
                    }
                    if (result.isActive) result.resumeWith(answer)
                }
            } catch (_: RejectedExecutionException) {
                slot.finish()
                result.resume(null)
            }
        }
    }
}
