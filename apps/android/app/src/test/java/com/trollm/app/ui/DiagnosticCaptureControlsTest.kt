package com.trollm.app.ui

import com.trollm.app.RunStartRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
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
}
