package com.trollm.app.ui

import com.trollm.app.RunStartRequest
import java.io.ByteArrayOutputStream
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import uniffi.trollm_uniffi.DiagnosticArchiveBudget
import uniffi.trollm_uniffi.DiagnosticLevel

class DiagnosticCaptureControlsTest {
    @Test fun newRunRequestsRequireExplicitCaptureConsent() {
        val request = RunStartRequest(
            flowSha = "a".repeat(64), sourceInstallation = null, sourceAssociation = null,
            submittedInput = "test", originalInput = "test", configuration = null, declaredSource = false,
        )
        assertEquals(DiagnosticLevel.OFF, request.diagnosticLevel)
        assertEquals(DiagnosticArchiveBudget.COMPACT, request.diagnosticBudget)
    }

    @Test fun legacySetupPermitsOptInAndExplicitCeilingsLimitChoices() {
        assertEquals(DiagnosticLevel.CONTENT, diagnosticCaptureCeiling(null))
        assertEquals(DiagnosticLevel.CONTENT, diagnosticCaptureCeiling("content"))
        assertEquals(DiagnosticLevel.RECEIPTS, diagnosticCaptureCeiling("receipts"))
        assertEquals(DiagnosticLevel.OFF, diagnosticCaptureCeiling("off"))
        assertEquals(DiagnosticLevel.OFF, diagnosticCaptureCeiling("unrecognized"))
    }

    @Test fun onlyAColdDiagnosticResumeWaitsForTheOriginalFlowIdentity() {
        assertFalse(resumeSetupReady(diagnosticBuild = true, workerActive = false, identityLoaded = false))
        assertTrue(resumeSetupReady(diagnosticBuild = true, workerActive = false, identityLoaded = true))
        assertTrue(resumeSetupReady(diagnosticBuild = true, workerActive = true, identityLoaded = false))
        assertTrue(resumeSetupReady(diagnosticBuild = false, workerActive = false, identityLoaded = false))
    }

    @Test fun traceBudgetIsSeparateFromTheArchiveAndReflectsConsent() {
        assertEquals("Up to 12 MiB for the timeline and 1 MiB for the archive per worker.",
            traceStorageDescription(DiagnosticArchiveBudget.COMPACT, DiagnosticLevel.RECEIPTS))
        assertEquals("Up to 96 MiB for the timeline and 64 MiB for the archive per worker.",
            traceStorageDescription(DiagnosticArchiveBudget.EXTENDED, DiagnosticLevel.CONTENT))
    }

    @Test fun incompleteWorkersAndKnownTraceLossAreVisibleEvenIfTheExportIsReadable() {
        val info = JSONObject().put("incompleteWorkers", 0).put("unavailable", false)
            .put("droppedPolls", 0).put("droppedBoundaries", 0)
        assertNull(traceCoverageMessage(info))
        info.put("incompleteWorkers", 1)
        assertTrue(traceCoverageMessage(info)!!.contains("Incomplete workers 1"))
        info.put("droppedBoundaries", 12).put("droppedPolls", 4).put("unavailable", true)
        val message = checkNotNull(traceCoverageMessage(info))
        assertTrue(message.contains("could not be recorded or read"))
        assertTrue(message.contains("Known dropped events 12"))
        assertTrue(message.contains("Missed polls 4"))
    }

    @Test fun traceExportStreamsExactBytesAndRejectsMissingOrInterruptedData() {
        val chunks = listOf(byteArrayOf(10, 2), byteArrayOf(64, 1), byteArrayOf()).iterator()
        val output = ByteArrayOutputStream()
        writeTrace(output, chunks::next)
        assertArrayEquals(byteArrayOf(10, 2, 64, 1), output.toByteArray())
        assertThrows(IllegalStateException::class.java) { writeTrace(output) { byteArrayOf() } }
        var reads = 0
        assertThrows(IllegalStateException::class.java) {
            writeTrace(output) {
                check(reads++ == 0)
                byteArrayOf(10, 2)
            }
        }
    }
}
