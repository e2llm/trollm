package com.trollm.app

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.security.MessageDigest

/** Bound document-provider reads before allocating the UniFFI bundle argument. */
object BundleInput {
    // Keep in sync with crates/trollm-flow/src/tar.rs::MAX_BUNDLE_BYTES.
    const val MAX_BYTES = 64 * 1024 * 1024

    /** Empty records a deliberately unpinned selection. Missing picker state requires a new selection. */
    internal fun verifySelection(bytes: ByteArray, selectedPin: String?) {
        if (selectedPin == null) throw NativeValidationException(nativeMessage(
            R.string.choose_the_file_again_to_confirm_its, english = "Choose the file again to confirm its checksum setting."))
        if (selectedPin.isEmpty()) return
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
        requireNative(digest == selectedPin, R.string.the_file_differs_from_the_reviewed_candidate,
            english = "The file differs from the reviewed candidate SHA-256.")
    }

    internal fun verifyPublication(bytes: ByteArray, expectedSize: Long, sha256: String, maximum: Int = MAX_BYTES) {
        require(expectedSize in 1..maximum.toLong() && bytes.size.toLong() == expectedSize) {
            "Publication length differs from the descriptor."
        }
        require(sha256.matches(Regex("[a-f0-9]{64}")))
        verifySelection(bytes, sha256)
    }

    internal fun read(input: InputStream, maxBytes: Int = MAX_BYTES): ByteArray {
        require(maxBytes >= 0 && maxBytes < Int.MAX_VALUE)
        val output = ByteArrayOutputStream(minOf(maxBytes, 8192))
        val buffer = ByteArray(8192)
        var total = 0
        while (true) {
            // Read one byte beyond the bound to distinguish an exact-size file from overflow.
            val count = input.read(buffer, 0, minOf(buffer.size, maxBytes - total + 1))
            if (count == -1) return output.toByteArray()
            if (count == 0) throw IOException("Selected file could not be read")
            if (count > maxBytes - total) {
                throw IOException("Bundle exceeds $maxBytes bytes")
            }
            output.write(buffer, 0, count)
            total += count
        }
    }
}
