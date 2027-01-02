package com.trollm.app

import java.io.InputStream
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException

/** A finite value from one snapshot. Acquisition, paths and Android grants stay with the host. */
internal fun interface InputReader<T> {
    fun decode(bytes: ByteArray): T
}

internal enum class NoteProblem { ACCESS, FORMAT, SIZE, FIELD, REVISION }
internal class NoteReadException(val problem: NoteProblem) : Exception(problem.name)

internal object PlainTextReader : InputReader<String> {
    override fun decode(bytes: ByteArray): String {
        val text = try {
            // Unlike String(bytes, UTF_8), the decoder rejects malformed sequences.
            Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString().removePrefix("\uFEFF")
        } catch (_: CharacterCodingException) {
            throw NoteReadException(NoteProblem.FORMAT)
        }
        if (text.isBlank() || text.any { it.isISOControl() && it !in "\t\n\r" }) {
            throw NoteReadException(NoteProblem.FORMAT)
        }
        return text
    }
}

internal fun <T> readSnapshot(
    input: InputStream,
    limit: Long,
    reader: InputReader<T>,
    declaredSize: Long? = null,
    cancelled: () -> Boolean = { false },
): T {
    require(limit in 1..FlowSharing.MAX_TEXT_BYTES)
    // One extra byte distinguishes a complete document at the limit from a cut-off prefix.
    val bytes = ByteArray(limit.toInt() + 1)
    var count = 0
    while (count < bytes.size) {
        if (cancelled()) throw InterruptedException()
        val n = input.read(bytes, count, minOf(4096, bytes.size - count))
        if (n == -1) break
        if (n <= 0 || n > bytes.size - count) throw NoteReadException(NoteProblem.ACCESS)
        count += n
    }
    if (count > limit) throw NoteReadException(NoteProblem.SIZE)
    if (declaredSize != null && declaredSize >= 0 && declaredSize != count.toLong()) {
        throw NoteReadException(NoteProblem.ACCESS)
    }
    if (cancelled()) throw InterruptedException()
    return reader.decode(bytes.copyOf(count))
}

internal fun isPlainNote(name: String?, mime: String?): Boolean =
    mime == "text/plain" && name != null && name.length > 4 && name.endsWith(".txt", ignoreCase = true)

internal fun FlowSetup.noteMapping(): ShareReceive? =
    sharing?.receive?.singleOrNull {
        it.interpretation == ShareInterpretation.TEXT && it.accepts("text/plain") && it.maxItems == 1
    }

internal fun FlowSetup.readNote(
    input: InputStream,
    mapping: ShareReceive,
    declaredSize: Long? = null,
    cancelled: () -> Boolean = { false },
): String {
    require(noteMapping() == mapping)
    val value = readSnapshot(input, mapping.maxBytes, PlainTextReader, declaredSize, cancelled)
    return mapping.textValue("text/plain", value, inputFields) ?: throw NoteReadException(NoteProblem.FIELD)
}
