package com.trollm.app.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class DiagnosticArchiveListingTest {
    private class ActiveRefusal : Exception()

    private fun <T> load(active: Boolean?, list: () -> List<T>) =
        loadDiagnosticArchiveListing(active, { it is ActiveRefusal }, list)

    @Test fun startupDefersUntilRunObservationAndActiveOffStaysQuiet() {
        var listCalls = 0
        fun loadAt(active: Boolean?) = load(active) {
            listCalls++
            listOf("worker archive")
        }

        val unknown = loadAt(null)
        assertEquals(DiagnosticArchiveListing.Loading, unknown)
        assertEquals(emptyList<String>(), diagnosticArchiveMessages(unknown, captureKnown = true, actionFeedback = null))

        val active = loadAt(true)
        assertEquals(DiagnosticArchiveListing.InProgress, active)
        assertEquals(emptyList<String>(), diagnosticArchiveMessages(active, captureKnown = false, actionFeedback = null))
        assertEquals(listOf("Detailed archive files are available when the run pauses or ends."),
            diagnosticArchiveMessages(active, captureKnown = true, actionFeedback = null))
        assertEquals(0, listCalls)

        assertEquals(DiagnosticArchiveListing.Ready(listOf("worker archive")), loadAt(false))
        assertEquals(1, listCalls)
    }

    @Test fun activeRefusalWaitsForParentObservationAfterOneReload() {
        var calls = 0
        val listing = load<String>(false) {
            calls++
            throw ActiveRefusal()
        }

        assertEquals(DiagnosticArchiveListing.InProgress, listing)
        assertEquals(2, calls)
        assertEquals(emptyList<String>(), diagnosticArchiveMessages(listing, captureKnown = false, actionFeedback = null))
    }

    @Test fun workerCanFinishBetweenNativeRefusalAndReload() {
        var calls = 0
        val listing = load(false) {
            if (++calls == 1) throw ActiveRefusal()
            listOf("worker archive")
        }

        assertEquals(DiagnosticArchiveListing.Ready(listOf("worker archive")), listing)
        assertEquals(2, calls)
    }

    @Test fun failedListingAndExportFeedbackAreIndependent() {
        val exportMessage = "Archive saved."
        var calls = 0
        val failed = load<String>(false) {
            calls++
            error("broken archive")
        }
        assertEquals(DiagnosticArchiveListing.Failed, failed)
        assertEquals(1, calls)
        assertEquals(listOf("Could not list detailed archive files.", exportMessage),
            diagnosticArchiveMessages(failed, captureKnown = true, actionFeedback = exportMessage))

        val ready = load(false) { emptyList<String>() }
        assertEquals(DiagnosticArchiveListing.Ready(emptyList<String>()), ready)
        assertEquals(listOf(exportMessage), diagnosticArchiveMessages(ready, captureKnown = true, actionFeedback = exportMessage))
    }
}
