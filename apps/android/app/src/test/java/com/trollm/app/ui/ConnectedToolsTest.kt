package com.trollm.app.ui

import com.trollm.app.R
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ConnectedToolsTest {
    @Test
    fun serviceLabelOmitsPrivatePathAndQuery() {
        assertEquals("https://example.org:8443", checkService("https://example.org:8443/private?token=x"))
        assertTrue(runCatching { checkService("https://user@example.org/mcp") }.isFailure)
        assertTrue(runCatching { checkService("http://example.org/mcp") }.isFailure)
    }

    @Test
    fun incompleteVisibilityIsDistinctFromAnAbsentTool() {
        val report = parseToolCheck(
            """
            {"status":"unavailable","issue":"login","protocol":null,"checkedAt":123,
             "tools":[{"name":"search","visible":null,"changed":false,"invalid":false,
                       "review":false,"arguments":[],"headers":[],"hints":{}}]}
            """.trimIndent(),
        )
        assertEquals(R.string.tool_check_unavailable, report.status)
        assertEquals(R.string.tool_check_login, report.issue)
        assertNull(report.protocol)
        assertNull(report.tools.single().visible)
        assertEquals(123L, report.checkedAt)
    }

    @Test
    fun capabilityHintsAndDriftRemainSeparate() {
        val report = parseToolCheck(
            """
            {"status":"attention","issue":null,"protocol":"2026-07-28","checkedAt":456,
             "tools":[{"name":"search","visible":true,"changed":true,"invalid":false,
                       "review":false,"arguments":["tenant"],"headers":["/tenant"],"hints":{"readOnlyHint":true}},
                      {"name":"read","visible":false,"changed":false,"invalid":false,
                       "review":false,"arguments":[],"headers":[],"hints":{}}]}
            """.trimIndent(),
        )
        assertEquals(R.string.tool_check_attention, report.status)
        assertEquals("2026-07-28", report.protocol)
        assertNull(report.issue)
        assertEquals(listOf("tenant"), report.tools.first().arguments)
        assertEquals(listOf("/tenant"), report.tools.first().headers)
        assertEquals(listOf("readOnlyHint=true"), report.tools.first().hints)
        assertTrue(report.tools.first().changed)
        assertEquals(false, report.tools.last().visible)
    }
}
