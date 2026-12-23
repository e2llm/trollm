package com.trollm.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import com.trollm.app.ui.buildDetailsText
import org.junit.Test

class NativeStringsTest {
    @Test
    fun inlineIdentifiersAndMixedProseUseDisplayIsolation() {
        val hash = "ea12ab34"
        assertEquals(hash, isolateDisplayValue(hash, rtl = false))
        assertEquals("\u2066" + hash + "\u2069", isolateDisplayValue(hash, rtl = true))
        assertEquals("\u20661.19 GB\u2069", isolateDisplayValue(modelByteSize(1_187_801_280), rtl = true))
        val mixed = "עברית https://example.org/flow"
        assertEquals("\u2068" + mixed + "\u2069", isolateDisplayValue(mixed, rtl = false))
        assertEquals("\u2068" + mixed + "\u2069", isolateDisplayValue(mixed, rtl = true))
        assertEquals("", isolateDisplayValue("", rtl = true))
        // The source identity or user prose is unchanged for copying and export.
        assertFalse(hash.contains('\u2069'))
        assertFalse(mixed.contains('\u2068'))
    }

    @Test
    fun purePresentationFallbackUsesEnglishAndStableNumbers() {
        assertEquals("Run ID: 7", nativeString(R.string.run_id_value, 7, english = "Run ID: %1\$s"))
        assertEquals("1 model", nativeQuantity(R.plurals.library_models_count, 1, "%1\$d model", "%1\$d models"))
        assertEquals("12 models", nativeQuantity(R.plurals.library_models_count, 12, "%1\$d model", "%1\$d models"))
    }

    @Test
    fun validationFormsKeepResourceIdentityAndTechnicalDetails() {
        val owned = assertThrows(NativeValidationException::class.java) {
            requireNative(false, R.string.use_the_endpoint_declared_by_this_flow, "browser",
                english = "Use the endpoint declared by this flow for %1\$s. Restore defaults.")
        }
        val fallback = nativeMessage(R.string.check_the_advanced_settings, english = "Check the advanced settings.")
        val error = validationUiError(owned, fallback)
        assertEquals(R.string.use_the_endpoint_declared_by_this_flow, error.presentation.single().id)
        assertEquals(listOf("browser"), error.presentation.single().arguments)
        assertEquals("Use the endpoint declared by this flow for browser. Restore defaults.", owned.message)
        assertEquals(owned.message, error.summary)
        assertEquals(null, error.details)

        val unexpected = validationUiError(IllegalArgumentException("Original diagnostic: /a/path"), fallback)
        assertEquals(R.string.check_the_advanced_settings, unexpected.presentation.single().id)
        assertEquals("Original diagnostic: /a/path", unexpected.details)
    }

    @Test
    fun copiedBuildDetailsUseTheOriginalEnglishReceipt() {
        val type = nativeMessage(R.string.diagnostics_value, "debug", english = "Diagnostics · %1\$s")
        val editor = "a".repeat(64)
        val perfetto = "v1.2-abc1234"
        assertEquals("trollm 2.5.0\nUpdate code 94\nDiagnostics · debug\n" +
            "Source revision Unknown\nEmbedded editor revision $editor\nPerfetto $perfetto",
            buildDetailsText("2.5.0", 94, type, null, EmbeddedBuildIdentity(editor, perfetto)))
        assertTrue(buildDetailsText("2.5.0", 94, type, null, null).endsWith(
            "Embedded editor revision Unknown\nPerfetto Unknown"))
    }

    @Test
    fun modelDownloadRetainsOriginalDiagnosticsAcrossLocaleChanges() {
        assertEquals("Download failed (Android code 5). Retry.", modelDownloadErrorText("Download failed (Android code 5). Retry."))
        assertEquals("Download cancelled. You can retry.", modelDownloadErrorText("Download cancelled. You can retry."))
        val unrecognized = "Original diagnostic: /a/path"
        assertEquals(unrecognized, modelDownloadErrorText(unrecognized))
        assertTrue(UiOperation.START_RUN.summary.contains("Check model setup"))
    }
}
