package com.trollm.app

import com.trollm.app.ui.renderEventJson
import com.trollm.app.ui.eventDisplay
import uniffi.trollm_uniffi.EventLine
import org.junit.Assert.*
import org.junit.Test

class EventRenderTest {
    @Test fun outcomeAcknowledgementDoesNotExposePrivateEvidence() {
        assertEquals("Outcome report acknowledged", render("tool_call_outcome_acknowledged",
            """{"contextSha256":"private","intentSeq":18446744073709551615}"""))
    }

    private fun render(type: String, json: String) = renderEventJson(type, 7uL, json)

    @Test fun attemptMeasurementsDoNotLookLikeRepeatedNodeExits() {
        assertEquals("Timing recorded: inspect", render("node_exited",
            """{"node":"inspect","phase":"attempt","measurement":{"attemptInclusiveNs":123}}"""))
        assertEquals("← inspect", render("node_exited", """{"node":"inspect"}"""))
        assertEquals("Timing recorded: ?", render("node_exited", """{"phase":"attempt"}"""))
    }

    @Test fun absentNullAndMalformedMeasurementsStayUnknown() {
        for (json in listOf("{}", "null", "not JSON", "")) {
            assertEquals("model[?] unknown→unknown tokens, unknown ms", render("model_call", json))
            assertEquals("artifact written (unknown bytes)", render("artifact_written", json))
        }
        for (value in listOf("null", "\"12\"", "\"unknown\"", "true", "[]", "{}", "-1", "-0.5", "0.5", "12.75")) {
            val fields = "{\"tokensIn\":$value,\"tokensOut\":$value,\"ms\":$value,\"bytes\":$value}"
            assertEquals("value $value", "model[?] unknown→unknown tokens, unknown ms", render("model_call", fields))
            assertEquals("value $value", "artifact written (unknown bytes)", render("artifact_written", fields))
        }
    }

    @Test fun invalidMeasurementDoesNotHideOtherRecordedValues() {
        assertEquals("model[coder] unknown→2 tokens, 3 ms",
            render("model_call", """{"slot":"coder","tokensIn":1.5,"tokensOut":2,"ms":3}"""))
        assertEquals("model[coder] 1→unknown tokens, 3 ms",
            render("model_call", """{"slot":"coder","tokensIn":1,"tokensOut":null,"ms":3}"""))
        assertEquals("model[coder] 1→2 tokens, unknown ms",
            render("model_call", """{"slot":"coder","tokensIn":1,"tokensOut":2,"ms":"3"}"""))
    }

    @Test fun actualZeroAndWholeMeasurementsRemainExact() {
        assertEquals("model[coder] 0→0 tokens, 0 ms",
            render("model_call", """{"slot":"coder","tokensIn":0,"tokensOut":0,"ms":0}"""))
        assertEquals("artifact written (0 bytes)", render("artifact_written", """{"bytes":0}"""))
        assertEquals("model[reasoner] 123→45 tokens, 678 ms",
            render("model_call", """{"slot":"reasoner","tokensIn":123,"tokensOut":45,"ms":678}"""))
        assertEquals("artifact written (2048 bytes)", render("artifact_written", """{"bytes":2048}"""))
        // Integral JSON numbers are valid regardless of decimal/exponent spelling.
        assertEquals("model[?] 0→2 tokens, 300 ms",
            render("model_call", """{"tokensIn":0.0,"tokensOut":2.0,"ms":3e2}"""))
    }

    @Test fun measurementsOutsideLongRangeDoNotWrapOrRoundIntoValidValues() {
        assertEquals("artifact written (9223372036854775807 bytes)",
            render("artifact_written", """{"bytes":9223372036854775807}"""))
        for (value in listOf("9223372036854775808", "18446744073709551616", "1e100", "9223372036854775806.5")) {
            assertEquals("value $value", "artifact written (unknown bytes)",
                render("artifact_written", """{"bytes":$value}"""))
        }
    }

    @Test fun finishReasonAppearsOnlyAsRecordedNonblankText() {
        val fields = """"tokensIn":1,"tokensOut":2,"ms":3"""
        for (finish in listOf("null", "\"\"", "\" \"", "false", "1", "{}")) {
            assertEquals("model[?] 1→2 tokens, 3 ms",
                render("model_call", "{$fields,\"finishReason\":$finish}"))
        }
        assertEquals("model[?] 1→2 tokens, 3 ms; finish length",
            render("model_call", "{$fields,\"finishReason\":\"length\"}"))
    }

    @Test fun retainedDisplayPreservesCopyTextAndOmitsUndisplayedPayload() {
        val event = EventLine(7uL, "model_call", """{"slot":"coder","tokensIn":5,"tokensOut":8,"ms":9,"response":"PRIVATE_REPLY"}""")
        val display = eventDisplay(event)
        assertEquals("#7 model[coder] 5→8 tokens, 9 ms", display.numbered(englishOnly = true))
        assertFalse(display.toString().contains("PRIVATE_REPLY"))
        assertEquals(display.numbered(englishOnly = true), display.numbered())
    }

    @Test fun renderingDoesNotExposeRawResponsesArgumentsOrUnknownEventPayloads() {
        val payload = """{"response":"PRIVATE_RESPONSE","args":{"secret":"PRIVATE_ARG"},"metadata":{"secret":"PRIVATE_METADATA"}}"""
        assertEquals("model[?] unknown→unknown tokens, unknown ms", render("model_call", payload))
        assertEquals("Tool arguments prepared", render("tool_call_prepared", payload))
        assertEquals("tool intent: browser.act", render("tool_call_intent",
            """{"server":"browser","tool":"act","args":{"secret":"PRIVATE_ARG"}}"""))
        assertEquals("unrecognized (#7)", render("unrecognized", payload))
        assertEquals("sifr_observation (#7)", render("sifr_observation", payload))
    }
}
