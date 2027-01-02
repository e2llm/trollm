package com.trollm.app

import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShareTypeLookupTest {
    @Test fun fileTypesStayOrderedAndADeniedItemRejectsTheEntireBatch() = runBlocking {
        val lookup = ShareTypeLookup()
        val files = listOf("image/jpeg", "text/plain")
        assertEquals(files, lookup.resolve(files) { it })
        assertNull(lookup.resolve(files) {
            if (it == "text/plain") throw SecurityException()
            it
        })
    }

    @Test fun deadlineReturnsBeforeAStalledProviderAndSkipsTheRestOfItsBatch() = runBlocking {
        val workers = Executors.newFixedThreadPool(2)
        val lookup = ShareTypeLookup(timeoutMillis = 500, worker = workers)
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val visited = mutableListOf<String>()
        try {
            val stale = async(start = CoroutineStart.UNDISPATCHED) {
                lookup.resolve(listOf("slow", "later")) { uri ->
                    visited.add(uri)
                    entered.countDown()
                    release.await(5, TimeUnit.SECONDS)
                    uri
                }
            }
            assertTrue(entered.await(2, TimeUnit.SECONDS))
            assertNull(withTimeout(2_000) { stale.await() })
            assertEquals(listOf("fresh"), lookup.resolve(listOf("fresh")) { it })
        } finally {
            release.countDown()
            workers.shutdown()
            assertTrue(workers.awaitTermination(5, TimeUnit.SECONDS))
        }
        assertEquals(listOf("slow"), visited)
    }

    @Test fun cancelledLookupsKeepTheirSlotsUntilWorkersExitAndCannotDeliverLate() = runBlocking {
        val pending = ArrayDeque<Runnable>()
        val lookup = ShareTypeLookup(worker = Executor { pending.addLast(it) })
        var reads = 0
        repeat(2) {
            val stale = async(start = CoroutineStart.UNDISPATCHED) {
                lookup.resolve(listOf("old")) { reads++; it }
            }
            stale.cancelAndJoin()
        }
        assertNull(withTimeout(1_000) { lookup.resolve(listOf("busy")) { reads++; it } })
        assertEquals(2, pending.size)
        while (pending.isNotEmpty()) pending.removeFirst().run()
        assertEquals(0, reads)
        val fresh = async(start = CoroutineStart.UNDISPATCHED) {
            lookup.resolve(listOf("new")) { it }
        }
        pending.removeFirst().run()
        assertEquals(listOf("new"), fresh.await())
    }
}
