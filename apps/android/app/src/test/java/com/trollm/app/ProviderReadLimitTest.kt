package com.trollm.app

import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ProviderReadLimitTest {
    @Test fun deadlineLeavesCapacityReservedWhileCloseIsPending() =
        stalledReads(cancelByUser = false)

    @Test fun cancellingByHandDoesNotFreeCapacityWhileProviderStillRuns() =
        stalledReads(cancelByUser = true)

    private fun stalledReads(cancelByUser: Boolean) = runBlocking {
        // Hold cleanup separately so both possible completion orders are deterministic.
        val pending = LinkedBlockingQueue<Runnable>()
        val limit = ProviderReadLimit(if (cancelByUser) 30_000L else 1_000L, Executor { pending.add(it) })
        val lookup = ShareTypeLookup(limit)
        val workers = Executors.newFixedThreadPool(2)
        val entered = CountDownLatch(2)
        val release = CountDownLatch(1)
        val followUps = AtomicInteger()
        var closed = 0
        try {
            val attempts = List(2) {
                async(start = CoroutineStart.UNDISPATCHED) {
                    limit.read(onCancel = { closed++ }) { request ->
                        entered.countDown()
                        release.await(10, TimeUnit.SECONDS)
                        // A late getType result must never start the following query.
                        request.ensureActive()
                        followUps.incrementAndGet()
                        "stale"
                    }
                }
            }
            val running = List(2) { workers.submit(pending.remove()) }
            assertTrue(entered.await(2, TimeUnit.SECONDS))
            if (cancelByUser) attempts.forEach { it.cancelAndJoin() }
            else attempts.forEach { assertNull(withTimeout(2_000) { it.await() }) }
            assertEquals(2, pending.size)

            fun finishReads() {
                release.countDown()
                running.forEach { it.get(2, TimeUnit.SECONDS) }
            }
            fun finishCleanup() = repeat(2) { pending.remove().run() }

            if (cancelByUser) finishCleanup() else finishReads()
            assertNull(withTimeout(1_000) { limit.read { "excess" } })
            assertNull(withTimeout(1_000) { lookup.resolve(listOf("busy")) { it } })
            assertEquals(if (cancelByUser) 0 else 2, pending.size)
            if (cancelByUser) finishReads() else finishCleanup()
            assertEquals(2, closed)
            assertEquals(0, followUps.get())

            val fresh = async(start = CoroutineStart.UNDISPATCHED) {
                limit.read { readSnapshot("A new draft".byteInputStream(), 8192, PlainTextReader) }
            }
            val shared = async(start = CoroutineStart.UNDISPATCHED) {
                lookup.resolveChecked(listOf("text/plain")) { mime, request ->
                    request.ensureActive()
                    mime
                }
            }
            repeat(2) { pending.remove().run() }
            assertEquals("A new draft", fresh.await())
            assertEquals(listOf("text/plain"), shared.await())
        } finally {
            release.countDown()
            workers.shutdownNow()
        }
    }

    @Test fun rejectedReadOrCleanupAndEarlyCancellationReturnBothSlots() = runBlocking {
        val pending = ArrayDeque<Runnable>()
        var reject = true
        var rejections = 0
        val limit = ProviderReadLimit(worker = Executor {
            if (reject) {
                rejections++
                throw RejectedExecutionException()
            }
            pending.addLast(it)
        })
        repeat(3) { assertNull(limit.read { "rejected" }) }
        assertEquals(3, rejections)
        reject = false
        var calls = 0
        val early = async(start = CoroutineStart.UNDISPATCHED) {
            limit.read(onCancel = { calls++ }) { calls++ }
        }
        early.cancelAndJoin()
        pending.removeFirst().run()
        assertTrue(pending.isEmpty())

        lateinit var interrupted: Deferred<String?>
        interrupted = async(start = CoroutineStart.UNDISPATCHED) {
            limit.read(onCancel = { calls++ }) {
                interrupted.cancel()
                "late"
            }
        }
        reject = true
        pending.removeFirst().run()
        interrupted.join()
        assertTrue(interrupted.isCancelled)
        assertEquals(4, rejections)
        assertEquals(0, calls)

        reject = false
        val retries = List(2) {
            async(start = CoroutineStart.UNDISPATCHED) { limit.read { "ok" } }
        }
        repeat(2) { pending.removeFirst().run() }
        retries.forEach { assertEquals("ok", it.await()) }
    }
}
