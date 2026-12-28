package com.trollm.app

import java.io.IOException
import java.io.ByteArrayOutputStream
import java.util.Base64
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class EmbeddedContentTest {
    @Test fun only_the_affected_emulator_requests_the_canvas_renderer() {
        assertEquals("$TRACE_URL#canvas2d", traceViewerUrl("ranchu"))
        for (hardware in listOf("qcom", "tensor", "", "unknown", "ranchu-other")) {
            assertEquals(TRACE_URL, traceViewerUrl(hardware))
        }
    }

    @Test fun provider_factory_and_partial_configuration_failures_are_contained() {
        var failures = 0
        val disposed = mutableListOf<String>()
        val absent = prepareEmbeddedResource<String>({ throw LinkageError("Provider unavailable") }, {}, { disposed.add(it) }) { failures++ }
        assertNull(absent)
        assertTrue(disposed.isEmpty())
        val partial = prepareEmbeddedResource({ "webview" }, { error("Provider configuration failed") }, { disposed.add(it) }) { failures++ }
        assertNull(partial)
        assertEquals(listOf("webview"), disposed)
        assertEquals(2, failures)
        assertEquals("healthy", prepareEmbeddedResource({ "healthy" }, {}, { disposed.add(it) }) { failures++ })
        assertEquals(2, failures)
    }

    @Test fun editor_disposal_defers_native_cleanup_and_rejects_late_review() {
        val scheduled = mutableListOf<String>()
        val owner = EmbeddedApprovalOwner { scheduled.add(it) }
        assertTrue(owner.adopt("first"))
        owner.close()
        assertFalse(owner.active)
        assertFalse(owner.adopt("late"))
        owner.close()
        assertEquals(listOf("first", "late"), scheduled)
        val second = EmbeddedApprovalOwner { scheduled.add(it) }
        assertTrue(second.adopt("confirmed"))
        second.confirmed("confirmed")
        second.close()
        assertEquals(listOf("first", "late"), scheduled)
    }

    @Test fun unshared_personal_start_requires_the_verified_installation_pin() {
        val pin = "a".repeat(64)
        assertEquals(pin, com.trollm.app.ui.verifiedAndroidStartInstallation(pin, personalFlow = true, exactRequired = false))
        assertThrows(IllegalStateException::class.java) {
            com.trollm.app.ui.verifiedAndroidStartInstallation(null, personalFlow = true, exactRequired = false)
        }
        assertNull(com.trollm.app.ui.verifiedAndroidStartInstallation(pin, personalFlow = false, exactRequired = false))
    }

    @Test fun embedded_routes_are_origin_scoped_and_block_unsafe_assets() {
        assertEquals("embedded/editor/index.html", EmbeddedRoutes.asset(EDITOR_HOST, "/"))
        assertEquals("embedded/editor/editor/trollm-flow.wasm", EmbeddedRoutes.asset(EDITOR_HOST, "/editor/trollm-flow.wasm"))
        assertEquals("embedded/perfetto/index.html", EmbeddedRoutes.asset(TRACE_HOST, "/perfetto/"))
        assertEquals("embedded/trace-shell/host.js", EmbeddedRoutes.asset(TRACE_HOST, "/shell/host.js"))
        listOf("/perfetto/index.html", "/input", "/offline.js", "/assets/../index.html", "/assets/%2e%2e/index.html",
            "/assets/./index.html", "/assets/service_worker.js", "/assets\\index.js").forEach { path ->
            assertNull(path, EmbeddedRoutes.asset(EDITOR_HOST, path))
        }
        assertNull(EmbeddedRoutes.asset(TRACE_HOST, "/editor/text-summary.tar"))
        assertNull(EmbeddedRoutes.asset("example.invalid", "/index.html"))
        assertEquals("application/wasm", EmbeddedRoutes.contentType("engine.wasm"))
        assertEquals("text/javascript", EmbeddedRoutes.contentType("worker.js"))
    }

    @Test fun bridge_checks_session_order_operations_and_actual_archive_size() {
        val messages = EditorMessages("session-one")
        fun request(id: Int, operation: String) = JSONObject().put("session", "session-one").put("id", id).put("operation", operation)
        val bytes = ByteArray(6) { it.toByte() }
        val review = request(1, "review").put("archive", Base64.getEncoder().encodeToString(bytes)).put("baseInstallation", "a".repeat(64))
        val received = messages.parse(review.toString()).action as EditorAction.Review
        assertArrayEquals(bytes, received.bytes)
        assertEquals("a".repeat(64), received.baseInstallation)
        assertThrows(IllegalArgumentException::class.java) { messages.parse(review.toString()) }
        assertThrows(IllegalArgumentException::class.java) { messages.parse(request(2, "export").put("session", "other").toString()) }
        assertThrows(IllegalStateException::class.java) { messages.parse(request(2, "start").toString()) }
        assertThrows(IllegalArgumentException::class.java) {
            messages.parse(request(2, "export").put("archive", Base64.getEncoder().encodeToString(ByteArray(MAX_EDITOR_ARCHIVE_BYTES + 1))).toString())
        }
        assertThrows(IllegalArgumentException::class.java) { messages.parse(request(2, "draftState").put("state", "saved").put("tool", true).toString()) }
        assertEquals(EditorAction.OpenInstalled, messages.parse(request(2, "openInstalled").toString()).action)
    }

    @Test fun language_changes_keep_the_current_session_and_leave_reply_ids_alone() {
        val messages = EditorMessages("session-one")
        val event = messages.language("he-IL")
        assertEquals(setOf("session", "event", "language"), event.keys().asSequence().toSet())
        assertEquals("session-one", event.getString("session"))
        assertEquals("language", event.getString("event"))
        assertEquals("he-IL", event.getString("language"))
        val reply = messages.reply(5L, true, null, null)
        assertEquals(5L, reply.getLong("id"))
        assertFalse(reply.has("event"))
    }

    @Test fun editor_replies_resolve_native_copy_without_rewriting_diagnostics_or_result_data() {
        val messages = EditorMessages("session-one")
        val translated = "تم إلغاء المراجعة. المسوّدة متاحة."
        val message = nativeMessage(R.string.editor_review_cancelled, english = translated)
        val failure = messages.reply(8L, false, message, null)
        assertEquals("session-one", failure.getString("session"))
        assertEquals(8L, failure.getLong("id"))
        assertFalse(failure.getBoolean("ok"))
        assertEquals(translated, failure.getString("error"))
        assertFalse(failure.has("result"))
        val detail = "未知 [E42] \"specific\""
        val diagnostic = messages.reply(9L, false, NativeMessage(id = null, english = detail), null)
        assertEquals(detail, diagnostic.getString("error"))
        val result = JSONObject().put("installation", "a".repeat(64))
        val installed = messages.reply(10L, true, null, result)
        assertTrue(installed.getBoolean("ok"))
        assertFalse(installed.has("error"))
        assertSame(result, installed.getJSONObject("result"))
    }

    @Test fun native_trace_claim_is_one_use_and_close_releases_producer() {
        val first = ByteArray(64 * 1024) { (it % 251).toByte() }
        val last = ByteArray(11) { 7 }
        val chunks = ArrayDeque(listOf(first, last, ByteArray(0)))
        var released = 0
        var pulls = 0
        val session = TraceViewerInput { TraceChunkSource({ pulls++; chunks.removeFirst() }, { released++ }) }
        val input = checkNotNull(session.claim())
        assertNull(session.claim())
        val result = ByteArrayOutputStream()
        val buffer = ByteArray(2048)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            result.write(buffer, 0, count)
        }
        assertArrayEquals(first + last, result.toByteArray())
        assertEquals(3, pulls)
        assertEquals(1, released)
        session.close()
        input.close()
        assertEquals(1, released)
        assertNull(session.claim())
    }

    @Test fun revocation_and_native_errors_never_look_like_eof() {
        var released = false
        val session = TraceViewerInput { TraceChunkSource({ byteArrayOf(1, 2) }, { released = true }) }
        val input = checkNotNull(session.claim())
        assertEquals(1, input.read())
        session.close()
        assertTrue(released)
        assertThrows(IOException::class.java) { input.read() }
        val failing = TraceViewerInput { TraceChunkSource({ error("corrupt") }, {}) }
        assertThrows(IOException::class.java) { checkNotNull(failing.claim()).read() }
        assertTrue(failing.isFinished)
    }
}
