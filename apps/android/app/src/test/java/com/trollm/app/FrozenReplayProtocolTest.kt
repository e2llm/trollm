package com.trollm.app

import java.io.ByteArrayInputStream
import java.nio.charset.CharacterCodingException
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import uniffi.trollm_uniffi.TrollmException

class FrozenReplayProtocolTest {
    private val runId = "500902ea-c1a9-4f3b-9a5d-9fe14a1cf789"
    private val modelSha = "a".repeat(64)

    @Test
    fun readsBoundedJsonWithStrictUtf8() {
        val exact = "x".repeat(FROZEN_PACK_LIMIT)
        assertEquals(exact, readFrozenPack(exact.byteInputStream()))
        assertThrows(IllegalArgumentException::class.java) { readFrozenPack("".byteInputStream()) }
        assertThrows(IllegalArgumentException::class.java) { readFrozenPack((exact + "x").byteInputStream()) }
        assertThrows(CharacterCodingException::class.java) {
            readFrozenPack(ByteArrayInputStream(byteArrayOf(0xc3.toByte(), 0x28)))
        }
    }

    @Test
    fun newImportUsesReceiptConsentAndPreviewMatchesExactModel() {
        val preview = FrozenReplayPreview.parse(
            """{"packSha256":"${"b".repeat(64)}","modelSha256":"$modelSha","engine":"llamaCpp","caseCount":4,
                "settings":{"contextTokens":2048,"temperature":0.1,"topP":0.95,"seed":9}}""",
        )
        assertTrue(preview.matches(modelSha, "llamaCpp"))
        assertFalse(preview.matches(modelSha, "bitnet"))
        assertFalse(preview.matches("b".repeat(64), "llamaCpp"))
        val first = FrozenReplayDraft("first pack", preview).copy(includeContent = true)
        val second = FrozenReplayDraft("second pack", preview)
        assertTrue(first.includeContent)
        assertFalse(second.includeContent)
        assertEquals("9", preview.seed)
    }

    @Test
    fun retainedExactCallsOfferReplayEvenWhenTheOriginalCallReturnedNoReply() {
        val report = JSONObject(
            """{
                "contentProvenance":{"exactReplay":true},
                "modelCalls":[
                    {"seq":10,"failed":true,"finishReason":null},
                    {"seq":14,"failed":false,"finishReason":"stop"}
                ],
                "content":{"calls":[
                    {"eventSeq":8,"request":{"prompt":"summarize","grammarGbnf":null},"responseText":"summary"},
                    {"eventSeq":9,"request":{"prompt":"choose","grammarGbnf":"root ::= x"},"responseText":"x"},
                    {"eventSeq":10,"request":{"prompt":"timeout","grammarGbnf":null},"responseText":null},
                    {"eventSeq":11,"request":{"prompt":"missing grammar field"},"responseText":"y"},
                    {"eventSeq":12,"request":{"prompt":"missing reply field","grammarGbnf":null}},
                    {"eventSeq":13,"request":{"prompt":"invalid reply field","grammarGbnf":null},"responseText":3},
                    {"eventSeq":14,"request":{"prompt":"reply conflicts with receipt","grammarGbnf":null},"responseText":null},
                    {"eventSeq":15,"request":{"prompt":"no failure receipt","grammarGbnf":null},"responseText":null}
                ]}
            }""",
        )
        val calls = savedModelCalls(report)
        assertEquals(listOf(8uL, 9uL, 10uL, 11uL, 12uL, 13uL, 14uL, 15uL), calls.map { it.eventSeq })
        assertEquals("summary", calls.first().response)
        assertNull(calls[2].response)
        assertEquals(listOf(true, true, true, false, false, false, false, false), calls.map { it.canRequestReplay })
        report.getJSONObject("contentProvenance").put("exactReplay", false)
        assertFalse(savedModelCalls(report).any { it.canRequestReplay })
        assertTrue(savedModelCalls(JSONObject()).isEmpty())
    }

    @Test
    fun pendingStartIsSingleUseAndCannotBeTakenByAnotherId() {
        val handoff = FrozenReplayHandoff<String>()
        assertTrue(handoff.enqueue(runId, "exact JSON"))
        assertFalse(handoff.enqueue("another", "other JSON"))
        assertNull(handoff.take("another"))
        assertEquals("exact JSON", handoff.take(runId))
        assertNull(handoff.take(runId))
        assertTrue(handoff.enqueue("another", "next JSON"))
        assertNull(handoff.take(runId))
        assertEquals("next JSON", handoff.take("another"))
    }

    @Test
    fun staleForegroundServiceDeliveryPromotesBeforeCheckingTheTicketAndOnlyStopsWithoutWork() {
        val handoff = FrozenReplayHandoff<String>()
        val events = mutableListOf<String>()
        fun deliver(requestId: String?, existingOwner: Boolean) {
            deliverFrozenReplayStart(
                hasForegroundWork = existingOwner,
                requestId = requestId,
                promote = { events += "promoted" },
                take = { id ->
                    events += "checked"
                    handoff.take(id)
                },
                launch = { _, request -> events += request },
                stopAttempt = { events += "stopped this start" },
            )
        }

        deliver(runId, existingOwner = false)
        assertEquals(listOf("promoted", "checked", "stopped this start"), events)
        events.clear()
        deliver(null, existingOwner = false)
        assertEquals(listOf("promoted", "stopped this start"), events)
        events.clear()

        assertTrue(handoff.enqueue(runId, "launched authorized request"))
        deliver("unrelated ticket", existingOwner = true)
        assertEquals(listOf("checked"), events)
        events.clear()
        deliver(runId, existingOwner = false)
        assertEquals(listOf("promoted", "checked", "launched authorized request"), events)
        events.clear()
        deliver(runId, existingOwner = true)
        assertEquals(listOf("checked"), events)
    }

    @Test
    fun processOwnerExpiresUndeliveredTicketButKeepsDeliveredStartPending() {
        val scheduled = mutableListOf<() -> Unit>()
        val owner = FrozenReplayLaunchOwner { scheduled.add(it) }
        val request = FrozenReplayStart("private pack", "private configuration", 10uL, false)
        val next = "643ab314-a2b6-4b8c-9780-87ec6e6d786f"

        assertTrue(owner.enqueue(runId, request))
        assertEquals(FrozenReplayLaunchState.Pending(runId), owner.state.value)
        scheduled.removeAt(0)()
        assertEquals(
            FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.SERVICE_DELIVERY),
            owner.state.value,
        )
        assertNull(owner.take(runId))

        assertTrue(owner.enqueue(next, request))
        assertEquals(request, owner.take(next))
        scheduled.removeAt(0)()
        assertEquals(FrozenReplayLaunchState.Pending(next), owner.state.value)
        owner.finish(next, FrozenReplayLaunchState.Started(runId))
        assertEquals(FrozenReplayLaunchState.Started(runId), owner.state.value)
    }

    @Test
    fun confirmedNativeRejectionsUseClosedRecoveryMessagesAndUnknownFailuresStayUnconfirmed() {
        fun reject(message: String) = frozenReplayNativeRejection(TrollmException.Run(message))
        assertEquals(
            FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.SAVED_SESSIONS_FULL),
            reject("delete a saved frozen replay before starting another"),
        )
        assertEquals(
            FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.ACTIVE_WORKER),
            reject("finish the active worker before starting frozen replay"),
        )
        val privateText = "/private/path/with-a-prompt"
        assertEquals(
            FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.REPLAY_PREFLIGHT),
            reject(privateText),
        )
        assertEquals(
            FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.LOCAL_STORAGE),
            frozenReplayNativeRejection(TrollmException.Io(privateText)),
        )
        assertEquals(
            FrozenReplayLaunchState.Unconfirmed,
            frozenReplayNativeRejection(IllegalStateException(privateText)),
        )
    }

    @Test
    fun interruptedAndCancelledRemainDistinctAndCannotCancelTerminalWorkers() {
        val running = FrozenReplayStatus.parse(runId, status("running", true))
        assertTrue(running.canCancel)
        assertFalse(running.canInspect)
        val cancelled = FrozenReplayStatus.parse(runId, status("cancelled", false))
        val interrupted = FrozenReplayStatus.parse(runId, status("interrupted", false))
        assertEquals(FrozenReplayState.CANCELLED, cancelled.state)
        assertEquals(FrozenReplayState.INTERRUPTED, interrupted.state)
        assertFalse(interrupted.canCancel)
        assertTrue(interrupted.canInspect)
        assertThrows(IllegalArgumentException::class.java) {
            FrozenReplayStatus.parse("another", status("running", true))
        }
        assertThrows(NoSuchElementException::class.java) {
            FrozenReplayStatus.parse(runId, status("notRecognized", false))
        }
    }

    @Test
    fun onlyLiveWorkerEvidenceBlocksNewReplayEvenWhenAnotherSavedReportIsUnreadable() {
        val unknown = FrozenReplaySaved("unreadable", null)
        val state = FrozenReplayUi(saved = listOf(unknown), historyUnavailable = true)
        assertTrue(state.startAvailable)
        val running = FrozenReplaySaved(runId, FrozenReplayStatus.parse(runId, status("running", true)))
        assertFalse(state.copy(saved = state.saved + running).startAvailable)
    }

    @Test
    fun exportsOnlyTheReviewedScopeAndCurrentReplay() {
        val receipts = report(includeContent = false)
        val export = FrozenReplayExport.parse(runId, false, receipts)
        assertArrayEquals(receipts.toByteArray(), export.bytes)
        assertEquals(1, export.hardwareSampleCount)
        val withReplies = report(includeContent = true, case = """{"responseText":"actual reply"}""")
        assertTrue(FrozenReplayExport.parse(runId, true, withReplies).preview.contains("actual reply"))
        assertThrows(IllegalStateException::class.java) { FrozenReplayExport.parse(runId, false, withReplies) }
        assertThrows(IllegalStateException::class.java) { FrozenReplayExport.parse("another", false, receipts) }
        assertThrows(IllegalStateException::class.java) {
            FrozenReplayExport.parse(runId, false, report(false, """{"responseText":"unexpected private reply"}"""))
        }
        assertThrows(IllegalStateException::class.java) {
            FrozenReplayExport.parse(runId, true, report(true, JSONObject().put("responseText", "x".repeat(FROZEN_REPORT_LIMIT)).toString()))
        }
    }

    @Test
    fun savedCallOriginRemainsVisibleInHistoryAndExport() {
        val originalStatus = status("succeeded", false)
        assertFalse(FrozenReplayStatus.parse(runId, originalStatus).capturedSource)
        val replayStatus = JSONObject(originalStatus).put("capturedSource", true).toString()
        assertTrue(FrozenReplayStatus.parse(runId, replayStatus).capturedSource)

        val originalReport = report(includeContent = false)
        assertFalse(FrozenReplayExport.parse(runId, false, originalReport).capturedSource)
        val replayReport = JSONObject(originalReport).put("capturedSource", JSONObject()).toString()
        assertTrue(FrozenReplayExport.parse(runId, false, replayReport).capturedSource)
    }

    private fun status(state: String, active: Boolean): String =
        """{"runId":"$runId","state":"$state","workerActive":$active,"planned":2,"completed":1,"contentCaptured":false}"""

    private fun report(includeContent: Boolean, case: String = "{}"): String =
        """{"format":"trollm.frozen-call-results.v1","runId":"$runId","includeContent":$includeContent,"cases":[$case],"deviceSamples":[{}]}"""
}
