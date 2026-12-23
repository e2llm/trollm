package com.trollm.app

/** Bounded recent technical text. Full evidence remains in the run journal. */
internal object TechnicalEvents {
    const val MAX_LINES = 256
    const val MAX_BYTES = 256 * 1024

    fun append(current: List<String>, incoming: List<String>): List<String> =
        append(current, incoming) { it.toByteArray(Charsets.UTF_8).size }

    fun <T> append(current: List<T>, incoming: List<T>, byteSize: (T) -> Int): List<T> {
        val recent = ArrayDeque<T>()
        var bytes = 0
        for (line in current + incoming) {
            val size = byteSize(line)
            if (size > MAX_BYTES) {
                recent.clear()
                bytes = 0
                continue
            }
            recent.addLast(line)
            bytes += size
            while (recent.size > MAX_LINES || bytes > MAX_BYTES) {
                bytes -= byteSize(recent.removeFirst())
            }
        }
        return recent.toList()
    }
}
