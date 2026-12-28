package com.trollm.app

import java.nio.channels.FileChannel
import java.nio.file.Files
import java.nio.file.StandardOpenOption
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import uniffi.trollm_uniffi.FlowInfo

class FlowSharingTest {
    private val flow = FlowInfo(sha256 = "a".repeat(64), id = "sample", version = 3u)

    private fun setup(sharing: String, fields: String = "[]"): FlowSetup {
        val input = if (fields == "[]") "" else ""","input":{"fields":$fields}"""
        return FlowSetup.parse("""{"format":"trollm.flow-setup.v2","title":"Sample","models":{}$input,"sharing":$sharing}""")
    }

    @Test fun existingSetupHasNoImplicitShareCapability() {
        val v1 = """{"format":"trollm.flow-setup.v1","title":"Sample","models":{}}"""
        assertNull(FlowSetup.parse(v1).sharing)
        val invalid = JSONObject(v1).put("sharing", JSONObject().put("version", 1))
        assertTrue(runCatching { FlowSetup.parse(invalid.toString()) }.isFailure)
    }

    @Test fun textSharesUseTheEditableLegacyInputAndHonorByteLimits() {
        val descriptor = setup(
            """{"version":1,"receive":[{"as":"text","mimeTypes":["text/plain"],"input":"${'$'}text","maxItems":1,"maxBytes":8}],"send":[{"source":"report","mimeType":"text/plain"}]}""",
        )
        val mapping = descriptor.sharing!!.receive.single()
        assertEquals("éé", mapping.textValue("text/plain", "éé", descriptor.inputFields))
        assertNull(mapping.textValue("text/plain", "ééééé", descriptor.inputFields))
        assertNull(mapping.textValue("text/uri-list", "passage", descriptor.inputFields))
        assertEquals(ShareSend(null, "text/plain"), descriptor.sharing.send.single())
    }

    @Test fun aPlainTextStoryArrivesInTheSummaryStarterAsAnEditableDraft() {
        val descriptor = setup(
            """{"version":1,"receive":[{"as":"text","mimeTypes":["text/plain"],"input":"${'$'}text","maxItems":1,"maxBytes":8192}]}""",
        )
        val story = "図書館で会いましょう。\nموعدنا الساعة السادسة.\n📚"
        val target = checkNotNull(descriptor.matchShare(flow, IncomingShare.Text("text/plain", story)))
        assertEquals(story, target.text)
        assertEquals("${'$'}text", target.mapping.input)
        assertEquals(ShareInterpretation.TEXT, target.mapping.interpretation)
        assertFalse(target.usesRemote)
        assertNull(descriptor.matchShare(flow, IncomingShare.Text("text/plain", "📚".repeat(2049))))
        assertNull(descriptor.matchShare(flow, IncomingShare.Text("text/html", story)))
    }

    @Test fun shareChooserShowsInstallationPrefixEvenForAUniqueTitleAndKeepsTheOldFallback() {
        val descriptor = setup(
            """{"version":1,"receive":[{"as":"text","mimeTypes":["text/plain"],"input":"${'$'}text","maxItems":1,"maxBytes":8192}]}""",
        )
        val target = checkNotNull(descriptor.matchShare(flow, IncomingShare.Text("text/plain", "story")))
        val installed = target.copy(installation = "0123456789abcdef".repeat(4))
        assertEquals("0123456789ab", installed.revisionPrefix(duplicateTitle = false))
        assertEquals("0123456789ab", installed.revisionPrefix(duplicateTitle = true))
        assertNull(target.revisionPrefix(duplicateTitle = false))
        assertEquals("a".repeat(12), target.revisionPrefix(duplicateTitle = true))
    }

    @Test fun urlSharesAcceptOneAddressAndRejectConflictingOrCredentialedLinks() {
        val descriptor = setup(
            """{"version":1,"receive":[{"as":"url","mimeTypes":["text/plain","text/uri-list"],"input":"url","maxItems":1,"maxBytes":2048}]}""",
            """[{"key":"url","kind":"url","label":"Page URL"}]""",
        )
        val mapping = descriptor.sharing!!.receive.single()
        assertEquals("https://example.org/a", mapping.textValue("text/plain",
            " https://example.org/a ", descriptor.inputFields))
        assertEquals("https://example.org/a", mapping.textValue("text/uri-list",
            "# Shared address\nhttps://example.org/a\n", descriptor.inputFields))
        assertNull(mapping.textValue("text/uri-list",
            "https://example.org/a\nhttps://example.org/b", descriptor.inputFields))
        assertNull(mapping.textValue("text/plain", "https://owner@example.org/", descriptor.inputFields))
        assertNull(mapping.textValue("text/plain", "file:///private/secret", descriptor.inputFields))
    }

    @Test fun attachmentsRequireADedicatedFieldAndDisjointMimeDeclarations() {
        val fields = """[{"key":"receipt","kind":"attachment","label":"Receipt"}]"""
        val source = """{"version":1,"receive":[{"as":"attachment","mimeTypes":["image/*","audio/*","application/pdf"],"input":"receipt","maxItems":3,"maxBytes":4096}]}"""
        val rule = setup(source, fields).sharing!!.receive.single()
        assertTrue(rule.accepts("image/png"))
        assertTrue(rule.accepts("audio/wav"))
        assertTrue(rule.accepts("application/pdf"))
        assertFalse(rule.accepts("application/octet-stream"))
        assertFalse(rule.acceptsAttachment("image/heic"))
        assertTrue(runCatching { setup(source.replace("image/*", "image/heic"), fields) }.isFailure)
        val generic = JSONObject(source).apply {
            getJSONArray("receive").getJSONObject(0).put("mimeTypes", org.json.JSONArray(listOf("*/*")))
        }.toString()
        val opaque = setup(generic, fields).sharing!!.receive.single()
        assertTrue(opaque.acceptsAttachment("application/octet-stream"))
        assertTrue(opaque.acceptsAttachment("image/heic"))
        assertTrue(runCatching { setup(source.replace("audio/*", "image/png"), fields) }.isFailure)
        assertTrue(runCatching { setup(source, fields.replace("attachment", "text")) }.isFailure)
        assertTrue(runCatching { setup(source.replace("4096", "8388609"), fields) }.isFailure)
        assertTrue(runCatching { setup(source.replace("\"maxItems\":3", "\"maxItems\":0"), fields) }.isFailure)
    }

    @Test fun genericFilesAndPlainTextCanUseSeparateInputFields() {
        val descriptor = setup(
            """{"version":1,"receive":[
                {"as":"attachment","mimeTypes":["*/*"],"input":"files","maxItems":3,"maxBytes":4096},
                {"as":"text","mimeTypes":["text/plain"],"input":"text","maxItems":1,"maxBytes":4096}
            ]}""",
            """[{"key":"files","kind":"attachment","label":"Files"},{"key":"text","label":"Text"}]""",
        )
        assertEquals(listOf(ShareInterpretation.ATTACHMENT, ShareInterpretation.TEXT),
            descriptor.sharing!!.receive.map { it.interpretation })
    }

    @Test fun restoredNavigationKeepsOnlyTheReferenceAndClearsItWhenTheRunStarts() {
        val draft = ShareDraft("receipt", "b".repeat(64),
            "11111111-1111-1111-1111-111111111111", "c".repeat(64))
        val nav = AppNavigation.flow(flow, "flow:sample").copy(sharedDraft = draft.save())
        val restored = AppNavigation.restore(nav.savedValues())
        assertEquals(draft, ShareDraft.restore(restored.sharedDraft!!))
        assertNull(restored.started("22222222-2222-2222-2222-222222222222").sharedDraft)
        assertNull(AppNavigation.restore(nav.savedValues().take(11)).sharedDraft)
    }

    @Test fun draftSweepPreservesPendingOwnedAndUnknownFiles() {
        val root = Files.createTempDirectory("trollm-test-share-drafts").toFile()
        fun draft(id: String) = root.resolve(id).apply {
            check(mkdir())
            resolve("lease").createNewFile()
            resolve("0.bin").writeBytes(byteArrayOf(1, 2, 3))
        }
        try {
            val abandoned = draft("11111111-1111-1111-1111-111111111111")
            val pending = draft("22222222-2222-2222-2222-222222222222")
            val owned = draft("33333333-3333-3333-3333-333333333333")
            val unknown = draft("44444444-4444-4444-4444-444444444444")
            unknown.resolve("unrecognized").writeText("leave in place")
            FileChannel.open(owned.resolve("lease").toPath(), StandardOpenOption.WRITE).use { channel ->
                channel.lock().use {
                    ShareDraftStore.sweepAbandoned(root, pending.name)
                    assertFalse(abandoned.exists())
                    assertTrue(pending.resolve("0.bin").exists())
                    assertTrue(owned.resolve("0.bin").exists())
                    assertTrue(unknown.resolve("unrecognized").exists())
                }
            }
            ShareDraftStore.sweepAbandoned(root)
            assertFalse(pending.exists())
            assertFalse(owned.exists())
            assertTrue(unknown.exists())
        } finally {
            root.deleteRecursively()
        }
    }

    @Test fun diagnosticShareExpiresWithoutDeletingValidOrUnownedFiles() {
        val root = Files.createTempDirectory("trollm-test-diagnostic-share").toFile()
        try {
            val ticket = root.resolve("share-7-1000-11111111-1111-1111-1111-111111111111.json")
            ticket.writeText("{}")
            val valid = root.resolve("share-7-2000-22222222-2222-2222-2222-222222222222.json")
            valid.writeText("{}")
            val saved = root.resolve("my-saved-diagnostics.json")
            saved.writeText("{}")
            val link = root.resolve("share-7-1000-33333333-3333-3333-3333-333333333333.json")
            Files.createSymbolicLink(link.toPath(), saved.toPath())
            val deadline = 1000L + TimedDiagnosticShares.LIFETIME_MS
            assertTrue(TimedDiagnosticShares.validAt(ticket, TimedDiagnosticShares.Time(7, deadline - 1)))
            assertFalse(TimedDiagnosticShares.validAt(ticket, TimedDiagnosticShares.Time(7, deadline)))
            assertFalse(TimedDiagnosticShares.validAt(ticket, TimedDiagnosticShares.Time(8, 5000)))
            TimedDiagnosticShares.sweep(root, TimedDiagnosticShares.Time(7, deadline))
            assertFalse(ticket.exists())
            assertTrue(valid.exists())
            assertTrue(saved.exists())
            assertTrue(Files.isSymbolicLink(link.toPath()))
        } finally {
            root.deleteRecursively()
        }
    }

    @Test fun remoteDeclarationDoesNotRequireAnOwnerGrantForDialogEligibility() {
        val remoteFlow = com.trollm.app.ui.SingleFlowOption(flow, "d".repeat(64), null, true)
        val localFlow = remoteFlow.copy(usesRemote = false)
        assertFalse(com.trollm.app.ui.singleFlowSelectionEnabled(false, remoteFlow))
        assertFalse(com.trollm.app.ui.singleFlowSelectionEnabled(true, null))
        assertTrue(com.trollm.app.ui.singleFlowSelectionEnabled(true, remoteFlow))
        assertTrue(com.trollm.app.ui.singleFlowSelectionEnabled(true, localFlow))
    }

    @Test fun operatorProfilePinsExactBundleAndRequiresACorrelatedAttempt() {
        val profile = SingleFlowSelection(flow, "d".repeat(64), allowIncoming = false, allowOutgoing = true,
            allowRemote = false, attempt = "11111111-1111-1111-1111-111111111111",
            runId = "22222222-2222-2222-2222-222222222222")
        assertEquals(profile, SingleFlowSelection.decode(profile.encode()))
        val incomplete = JSONObject(profile.encode()).apply { remove("attempt") }
        assertTrue(runCatching { SingleFlowSelection.decode(incomplete.toString()) }.isFailure)
        assertNull(SingleFlowSelection.decode(profile.copy(attempt = null, runId = null).encode()).runId)
    }
}
