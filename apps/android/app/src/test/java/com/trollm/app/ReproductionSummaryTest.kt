package com.trollm.app

import com.trollm.app.ui.reproductionFields
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import uniffi.trollm_uniffi.DiagnosticBuildIdentity

class ReproductionSummaryTest {
    private fun report() = JSONObject()
        .put("device", JSONObject().put("apkSha256", "a".repeat(64)).put("revision", "b".repeat(40)))
        .put("installationSha256", "c".repeat(64))
        .put("models", JSONArray(listOf(JSONObject().put("modelSha256", "d".repeat(64)))))
        .put("level", "receipts")

    @Test fun legacyReportDoesNotAcquireTodaysAppOrArbitraryTopLevelValues() {
        val report = report().put("appVersion", "untrusted app")
            .put("editorRevision", "untrusted editor").put("perfettoRevision", "untrusted viewer")
        val fields = reproductionFields(report).toMap()
        val summary = fields.entries.joinToString("\n") { (label, value) -> label + value }
        assertTrue(fields["App APK SHA-256 · "] == "a".repeat(64))
        assertTrue(summary.contains("App APK SHA-256 · " + "a".repeat(64)))
        assertTrue(summary.contains("Source revision · " + "b".repeat(40)))
        assertTrue(summary.contains("App version · Unknown"))
        assertTrue(summary.contains("Update code · Unknown"))
        assertTrue(summary.contains("Editor revision · Unknown"))
        assertTrue(summary.contains("Perfetto viewer revision · Unknown"))
        assertFalse(summary.contains("untrusted"))
    }

    @Test fun capturedPreviewVersionAndExactEmbeddedRevisionsAppearInHistoricalDetails() {
        val build = DiagnosticBuildIdentity(
            appVersion = "2.4.0-preview.7",
            appVersionCode = 9207u,
            editorRevision = "e".repeat(64),
            perfettoRevision = "v59.1-1e9c61e98",
        )
        val fields = reproductionFields(report(), build)
        val summary = fields.joinToString("\n") { (label, value) -> label + value }
        assertTrue(summary.contains("App version · 2.4.0-preview.7"))
        assertTrue(summary.contains("Update code · 9207"))
        assertTrue(summary.contains("Editor revision · " + "e".repeat(64)))
        assertTrue(summary.contains("Perfetto viewer revision · v59.1-1e9c61e98"))
        assertTrue(summary.contains("Model SHA-256 · " + "d".repeat(64)))
    }

    @Test fun appVersionRemainsAvailableWithoutEmbeddedIdentity() {
        val build = DiagnosticBuildIdentity("2.4.0", 92u, null, null)
        val fields = reproductionFields(report(), build)
        val summary = fields.joinToString("\n") { (label, value) -> label + value }
        assertTrue(summary.contains("App version · 2.4.0"))
        assertTrue(summary.contains("Update code · 92"))
        assertTrue(summary.contains("Editor revision · Unknown"))
        assertTrue(summary.contains("Perfetto viewer revision · Unknown"))
    }
}
