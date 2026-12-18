package com.trollm.app

import java.io.IOException
import java.io.InputStream
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** One stream per view, with bounded pulls from the native export. */
internal class TraceViewerInput(private val opener: () -> TraceChunkSource) : AutoCloseable {
    private val claimed = AtomicBoolean()
    private val closed = AtomicBoolean()
    private val source = AtomicReference<TraceChunkSource?>()
    @Volatile internal var lastProgressNs: Long = System.nanoTime()
        private set
    internal val isFinished get() = closed.get()

    fun claim(): InputStream? {
        if (closed.get() || !claimed.compareAndSet(false, true)) return null
        lastProgressNs = System.nanoTime()
        val opened = try { opener() } catch (error: Exception) { close(); throw error }
        source.set(opened)
        if (closed.get()) {
            source.getAndSet(null)?.close()
            return null
        }
        return object : InputStream() {
            private var chunk = ByteArray(0)
            private var offset = 0
            private var eof = false

            override fun read(): Int {
                val one = ByteArray(1)
                return if (read(one, 0, 1) == -1) -1 else one[0].toInt() and 255
            }

            override fun read(bytes: ByteArray, start: Int, length: Int): Int {
                if (start < 0 || length < 0 || start > bytes.size - length) throw IndexOutOfBoundsException()
                if (length == 0) return 0
                if (eof) return -1
                if (closed.get()) throw IOException("Trace viewer is closed")
                if (offset == chunk.size) {
                    chunk = try { opened.next() }
                    catch (_: Exception) {
                        close()
                        throw IOException("Trace export did not finish")
                    }
                    offset = 0
                    if (closed.get()) throw IOException("Trace viewer is closed")
                    if (chunk.isEmpty()) {
                        eof = true
                        close()
                        return -1
                    }
                    if (chunk.size > 64 * 1024) {
                        close()
                        throw IOException("Trace export returned an oversized chunk")
                    }
                }
                val n = minOf(length, chunk.size - offset)
                chunk.copyInto(bytes, start, offset, offset + n)
                offset += n
                lastProgressNs = System.nanoTime()
                if (closed.get()) throw IOException("Trace viewer is closed")
                return n
            }

            override fun close() = this@TraceViewerInput.close()
        }
    }

    override fun close() {
        closed.set(true)
        source.getAndSet(null)?.close()
    }
}

internal class TraceChunkSource(val next: () -> ByteArray, private val release: () -> Unit) : AutoCloseable {
    override fun close() = release()
}
