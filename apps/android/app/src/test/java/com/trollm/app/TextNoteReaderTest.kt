package com.trollm.app

import java.io.ByteArrayInputStream
import java.io.InputStream
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import uniffi.trollm_uniffi.FlowInfo

class TextNoteReaderTest {
    private val flow = FlowInfo(sha256 = "a".repeat(64), id = "summarize", version = 1u)
    private val setup = FlowSetup.parse("""{
      "format":"trollm.flow-setup.v2","title":"Notes","models":{},
      "sharing":{"version":1,"receive":[{"as":"text","mimeTypes":["text/plain"],"input":"${'$'}text","maxItems":1,"maxBytes":8192}]}
    }""")
    private val mapping = checkNotNull(setup.noteMapping())

    private fun read(bytes: ByteArray, declared: Long? = null) =
        setup.readNote(bytes.inputStream(), mapping, declared)

    private fun fails(problem: NoteProblem, block: () -> Unit) {
        assertEquals(problem, assertThrows(NoteReadException::class.java) { block() }.problem)
    }

    @Test fun strictUtf8AndTheExactByteLimitApplyBeforeAnyEdit() {
        val edge = "📚".repeat(2048)
        assertEquals(edge, read(edge.toByteArray(), 8192))
        fails(NoteProblem.SIZE) { read((edge + "a").toByteArray(), 2) }
        fails(NoteProblem.FORMAT) { read("a".repeat(8191).toByteArray() + 0xc3.toByte()) }
        // The signature is part of the byte budget. Line endings and literal bindings survive.
        val body = "  אבג\r\n\t{{ user_input }}\nhttps://example.org/  \n"
        assertEquals(body, read(("\uFEFF" + body).toByteArray(), -1))
        fails(NoteProblem.SIZE) { read(("\uFEFF" + edge).toByteArray()) }
        for (invalid in listOf("", " \r\t", "\uFEFF", "aa\u0000bb", "a\u001fb", "a\u007fb")) {
            fails(NoteProblem.FORMAT) { read(invalid.toByteArray()) }
        }
    }

    @Test fun sizeMetadataDoesNotChooseTheAmountRead() {
        val bytes = "Take a note.".toByteArray()
        assertEquals("Take a note.", read(bytes, null))
        fails(NoteProblem.ACCESS) { read(bytes, 2) }
        fails(NoteProblem.ACCESS) { read(bytes, 1000000) }
        val unbounded = object : InputStream() {
            var seen = 0
            override fun read(): Int = error("Reads must be bounded")
            override fun read(bytes: ByteArray, offset: Int, count: Int): Int {
                val n = minOf(count, 53)
                bytes.fill(65, offset, offset + n)
                seen += n
                return n
            }
        }
        fails(NoteProblem.SIZE) { setup.readNote(unbounded, mapping, 1) }
        assertEquals(8193, unbounded.seen)
        assertThrows(IllegalArgumentException::class.java) {
            readSnapshot(bytes.inputStream(), 49153L, PlainTextReader)
        }
    }

    @Test fun incompleteOrRevokedReadsNeverReachTheReader() {
        var decoded = false
        val reader = InputReader { decoded = true }
        val lost = object : ByteArrayInputStream(ByteArray(5000)) {
            override fun read(b: ByteArray, off: Int, len: Int): Int {
                if (pos > 0) throw SecurityException("revoked")
                return super.read(b, off, len)
            }
        }
        assertThrows(SecurityException::class.java) { readSnapshot(lost, 8192, reader) }
        var checks = 0
        assertThrows(InterruptedException::class.java) {
            readSnapshot(ByteArray(5000).inputStream(), 8192, reader) { ++checks >= 2 }
        }
        assertFalse(decoded)
    }

    @Test fun snapshotReaderCanAddressAValueWithoutAFileOrPlatformObject() {
        val signal = byteArrayOf(4, 8, 15)
        val select = InputReader { bytes -> bytes[1].toInt() }
        val original = readSnapshot(signal.inputStream(), 3, select)
        signal[1] = 9
        assertEquals(8, original)
        assertEquals(8, readSnapshot(byteArrayOf(4, 8, 15).inputStream(), 3, select))
    }

    @Test fun onlyAnExplicitTextReceiverAcceptsOnePlainNote() {
        assertTrue(isPlainNote("Year 1.TXT", "text/plain"))
        assertFalse(isPlainNote("note.txt.md", "text/plain"))
        assertFalse(isPlainNote("note.txt", "text/html"))
        assertFalse(isPlainNote("note.txt", null))
        assertFalse(isPlainNote(null, "text/plain"))
        assertTrue(setup.shareOptions(flow, IncomingShare.Files(emptyList())).isEmpty())
        val target = setup.shareOptions(flow, IncomingShare.Text("text/plain", "an inline share")).single()
        assertFalse(target.readsNote)
        assertEquals("an inline share", target.text)
        val url = mapping.copy(interpretation = ShareInterpretation.URL)
        assertNull(setup.copy(sharing = FlowSharing(listOf(url), emptyList())).noteMapping())
        assertThrows(IllegalArgumentException::class.java) { setup.readNote("hello".byteInputStream(), url) }
        assertThrows(IllegalArgumentException::class.java) {
            setup.readNote("hello".byteInputStream(), mapping.copy(maxBytes = 49152))
        }
    }

    @Test fun fieldLimitsCountCharactersAndEditsStayWithTheirInstalledRevision() {
        val field = StructuredInputField("note", "Text", maxLength = 2)
        val typed = mapping.copy(input = "note")
        val up = setup.copy(inputFields = listOf(field), sharing = FlowSharing(listOf(typed), emptyList()))
        assertEquals("📚📚", up.readNote("📚📚".byteInputStream(), typed))
        fails(NoteProblem.FIELD) { up.readNote("abc".byteInputStream(), typed) }
        val target = ShareTarget(flow, up, typed, installation = "e".repeat(64))
        var edited = "existing"
        val editor = NoteEditor(target) { edited = it }
        assertFalse(editor.matches(target.copy(installation = "f".repeat(64))))
        assertFalse(editor.matches(target.copy(mapping = mapping)))
        assertTrue(editor.matches(target))
        assertEquals("existing", edited)
        editor.applyText("ok")
        assertEquals("ok", edited)
    }

    @Test fun pickerReturnDuringRecreationUsesOriginalPinThenWaitsForTheMatchingEditor() {
        val picker = NotePicker()
        val target = ShareTarget(flow, setup, mapping, installation = "e".repeat(64))
        picker.begin("first", target)
        assertNull(picker.finish("other"))
        val original = checkNotNull(picker.finish("first"))
        assertNull(picker.finish("first"))
        val preview = IncomingShareViewModel.Stage.NotePreview(original, "replacement", "first")
        var field = "before"
        val editor = NoteEditor(target) { field = it }
        assertEquals(NoteDelivery.WAIT, preview.delivery("first", NoteSlot.Waiting))
        assertEquals(NoteDelivery.CHANGED, preview.delivery("first", NoteSlot.Unavailable))
        assertEquals(NoteDelivery.CHANGED, preview.delivery("first",
            NoteEditor(target.copy(installation = "b".repeat(64))) { error("wrong editor") }))
        assertEquals(NoteDelivery.CHANGED, preview.delivery("other", editor))
        assertEquals("before", field)
        assertEquals(NoteDelivery.REPLACE, preview.delivery("first", editor))
        editor.applyText(preview.value)
        assertEquals("replacement", field)
        // A deliberate share into a different flow can still open a fresh setup.
        val other = IncomingShareViewModel.Stage.NotePreview(target, "new", null)
        assertEquals(NoteDelivery.NEW, other.delivery("first", NoteSlot.Waiting))
    }

    @Test fun aNoteReturnsFromConnectionsOrReplayToTheSameDraftBeforeConfirmation() {
        val typed = mapping.copy(input = "note")
        val files = ShareReceive(listOf("*/*"), ShareInterpretation.ATTACHMENT, "files", 1, 8192)
        val descriptor = setup.copy(
            inputFields = listOf(StructuredInputField("note", "Note"), StructuredInputField("topic", "Topic"),
                StructuredInputField("files", "Files", kind = "attachment")),
            sharing = FlowSharing(listOf(typed, files), emptyList()),
        )
        val pin = "e".repeat(64)
        val target = ShareTarget(flow, descriptor, typed, installation = pin)
        val attachment = ShareDraft("files", "f".repeat(64), filesId = "lease", installation = pin)
        val draft = AppNavigation.flow(flow, "flow:first").copy(sharedDraft = attachment.save())
        for (page in listOf(draft.connections("service", "https://example.org/mcp"), draft.frozenReplay(true))) {
            val restored = AppNavigation.restore(page.savedValues())
            assertNull(restored.noteDraftKey)
            assertNull(restored.noteDraftFor("b".repeat(64)))
            val returned = checkNotNull(restored.noteDraftFor(target.flow.sha256))
            assertEquals(draft, returned)
            assertEquals(draft, returned.noteDraftFor(flow.sha256))
            val preview = IncomingShareViewModel.Stage.NotePreview(target, "after", returned.noteDraftKey)
            val waiting = NoteSlot.forDraft(null, editable = true, setupFinished = false) { _, _ -> error("loading") }
            assertEquals(NoteDelivery.WAIT, preview.delivery(returned.noteDraftKey, waiting))
            val fields = mutableMapOf("note" to "before", "topic" to "keep", "files" to attachment.value)
            val slot = NoteSlot.forDraft(target, editable = true, setupFinished = true) { key, value ->
                fields[key] = value
            }
            assertEquals(NoteDelivery.REPLACE, preview.delivery(returned.noteDraftKey, slot))
            // Dismissing the preview at this point leaves every field untouched.
            assertEquals("before", fields["note"])
            (slot as NoteEditor).applyText(preview.value)
            assertEquals(mapOf("note" to "after", "topic" to "keep", "files" to attachment.value), fields)
            assertEquals(attachment, ShareDraft.restore(checkNotNull(returned.sharedDraft)))
        }
    }

    @Test fun nonEditableAndStartedScreensCannotWaitForeverOrAcceptALateNote() {
        val draft = AppNavigation.flow(flow, "flow:original")
        val target = ShareTarget(flow, setup, mapping, installation = "e".repeat(64))
        val preview = IncomingShareViewModel.Stage.NotePreview(target, "after", draft.noteDraftKey)
        for (finished in listOf(false, true)) {
            val blocked = NoteSlot.forDraft(target, editable = false, setupFinished = finished) { _, _ -> error("blocked") }
            assertEquals(NoteSlot.Unavailable, blocked)
            assertEquals(NoteDelivery.CHANGED, preview.delivery(draft.noteDraftKey, blocked))
        }
        val unavailable = NoteSlot.forDraft(null, editable = true, setupFinished = true) { _, _ -> error("no setup") }
        assertEquals(NoteSlot.Unavailable, unavailable)
        val started = draft.started("1d91cad6-3026-47d2-b790-5427e71e83f1")
        assertEquals(draft.runScreenKey, started.runScreenKey)
        assertNull(started.noteDraftFor(flow.sha256))
        assertNull(started.frozenReplay(true).noteDraftFor(flow.sha256))
        assertNull(draft.copy(sourceInstallation = "external").connections().noteDraftFor(flow.sha256))
        val stale = NoteEditor(target) { error("already started") }
        assertEquals(NoteDelivery.CHANGED, preview.delivery(started.noteDraftKey, stale))
        assertEquals(NoteDelivery.CHANGED, preview.delivery(started.noteDraftKey, NoteSlot.Waiting))
    }
}
