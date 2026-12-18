package com.trollm.app

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class PersonalWorkspaceTest {
    private val origin = "https://workspace.example"
    private val identity = PersonalIdentity(origin, "7".repeat(64), "a".repeat(64), null)
    private val project = "personal-" + "1".repeat(32)
    private val clock = 1_800_000_000L
    private val bytes = "candidate archive data".toByteArray()
    private val first = PersonalDescriptor(project, 1, "Summary", "1".repeat(64), MorayPortable.sha(bytes), "2".repeat(64), bytes.size, null, null, "trollm.editor.text.v1")
    private val second = first.copy(version = 2, title = "Action items", revision = "3".repeat(64), flowSha256 = "4".repeat(64), parent = first.revision, authoredBase = first.revision)
    private fun invitation() = JSONObject().put("origin", origin).put("instanceId", identity.instanceId)
        .put("certificateSha256", identity.certificateSha256).put("publicKeySha256", JSONObject.NULL)
        .put("code", "ABCDEFGHIJKLMNOP").put("expiresAt", clock + 200).put("projectId", project)
    private fun PersonalDescriptor.json() = JSONObject().put("projectId", projectId).put("version", version)
        .put("title", title).put("revision", revision).put("archiveSha256", archiveSha256).put("flowSha256", flowSha256)
        .put("byteSize", byteSize).put("parent", parent ?: JSONObject.NULL)
        .put("authoredBase", authoredBase ?: JSONObject.NULL).put("reader", reader)
    private fun json(value: JSONObject) = PersonalResponse(200, emptyMap(), value.toString().toByteArray())
    private fun status(code: Int) = PersonalResponse(code, emptyMap(), byteArrayOf())

    private class Custody : PersonalCustody {
        private var stored: PersonalGrant? = null
        var afterPair: (() -> Unit)? = null
        override fun current() = stored
        override fun pair(grant: PersonalGrant, operation: PersonalOperation) {
            operation.requireLive(); check(stored == null); stored = grant
            afterPair?.invoke()
        }
        override fun clear(expectedGeneration: String): PersonalGrant? {
            val grant = stored ?: return null
            if (grant.generation != expectedGeneration) throw PersonalFailure("GRANT_CHANGED")
            stored = null
            return grant
        }
        override fun <T> withGrant(generation: String, action: (PersonalGrant) -> T): T {
            val grant = stored?.takeIf { it.generation == generation } ?: throw PersonalFailure("GRANT_CHANGED")
            return action(grant)
        }
    }

    private inner class Fixture : PersonalWire {
        var head = first
        var advertised = identity
        var redeemed = false
        var revoked = false
        var downloaded = bytes
        var changedDescriptor: PersonalDescriptor? = null
        var afterDownload: (() -> Unit)? = null
        var revokeStatus = 204
        var onRevoke: (() -> Unit)? = null
        var authorizedRequests = 0
        var bundleReads = 0
        private val grantId = "b".repeat(32)
        private val token = "c".repeat(64)
        private var device: String? = null

        override fun request(identity: PersonalIdentity, method: String, path: String, grant: PersonalGrant?, body: ByteArray?,
            limit: Int, operation: PersonalOperation): PersonalResponse {
            assertEquals(this@PersonalWorkspaceTest.identity, identity)
            assertTrue(path.startsWith("/api/personal/v1/"))
            assertFalse(path.contains(token))
            assertFalse(path.contains("ABCDEFGHIJKLMNOP"))
            val route = path.removePrefix("/api/personal/v1")
            if (route == "/status") {
                assertNull(grant)
                return json(JSONObject().put("version", 1).put("origin", advertised.origin)
                    .put("instanceId", advertised.instanceId).put("certificateSha256", advertised.certificateSha256 ?: JSONObject.NULL)
                    .put("publicKeySha256", advertised.publicKeySha256 ?: JSONObject.NULL))
            }
            if (route == "/pairings/redeem") {
                assertNull(grant)
                assertEquals("POST", method)
                if (redeemed) return status(401)
                val request = JSONObject(body!!.toString(Charsets.UTF_8))
                assertEquals("ABCDEFGHIJKLMNOP", request.getString("code"))
                device = request.getString("deviceId")
                redeemed = true
                return json(JSONObject().put("projectId", project).put("grantId", grantId).put("token", token))
            }
            assertEquals(device, grant?.deviceId)
            assertEquals(token, grant?.token)
            assertEquals(grantId, grant?.grantId)
            authorizedRequests++
            if (revoked) return status(401)
            if (method == "DELETE") {
                assertEquals("/grants/$grantId", route)
                onRevoke?.invoke()
                revoked = revokeStatus == 204
                return status(revokeStatus)
            }
            if (route == "/projects/$project") return json(JSONObject().put("head", head.json())
                .put("revisions", JSONArray(listOf(head.json()) + if (head == second) listOf(first.json()) else emptyList())))
            val descriptor = changedDescriptor ?: if (route.contains(second.revision)) second else first
            if (route.endsWith("/bundle")) {
                bundleReads++
                assertEquals(descriptor.byteSize, limit)
                afterDownload?.invoke()
                return PersonalResponse(200, mapOf("content-type" to "application/octet-stream", "content-length" to downloaded.size.toString()), downloaded)
            }
            return json(descriptor.json())
        }
    }
    private fun client(store: Custody, fixture: Fixture): PersonalWorkspace {
        var seed = 0
        return PersonalWorkspace(store, fixture, { clock }) { (++seed).toString(16).padStart(32, '0') }
    }
    private fun paired(client: PersonalWorkspace): PersonalGrant = client.pair(PersonalInvitation.parse(invitation().toString(), clock), PersonalOperation())

    @Test fun invitation_requires_bounded_one_use_code_and_exact_https_origin() {
        assertEquals(identity, PersonalInvitation.parse(invitation().toString(), clock).identity)
        for (bad in listOf("http://workspace.example", "https://example.net/path", "https://user@workspace.example", "https://workspace.example?token=x",
            "https://workspace.example#fragment", "https://workspace.example:0")) {
            assertThrows(Exception::class.java) { PersonalInvitation.parse(invitation().put("origin", bad).toString(), clock) }
        }
        assertThrows(Exception::class.java) { PersonalInvitation.parse(invitation().put("certificateSha256", "wrong").toString(), clock) }
        assertThrows(Exception::class.java) { PersonalInvitation.parse(invitation().put("instanceId", "wrong").toString(), clock) }
        assertThrows(Exception::class.java) { PersonalInvitation.parse(invitation().put("publicKeySha256", "c".repeat(64)).toString(), clock) }
        assertThrows(Exception::class.java) { PersonalInvitation.parse(invitation().put("certificateSha256", JSONObject.NULL).toString(), clock) }
        val public = PersonalInvitation.parse(invitation().put("certificateSha256", JSONObject.NULL).put("publicKeySha256", "d".repeat(64)).toString(), clock)
        assertEquals("d".repeat(64), public.identity.publicKeySha256)
        assertThrows(Exception::class.java) { PersonalInvitation.parse(invitation().put("code", "short").toString(), clock) }
        assertThrows(PersonalFailure::class.java) { PersonalInvitation.parse(invitation().put("expiresAt", clock - 1).toString(), clock) }
        assertThrows(PersonalFailure::class.java) { PersonalInvitation.parse(invitation().put("expiresAt", clock + 301).toString(), clock) }
        assertThrows(Exception::class.java) { PersonalInvitation.parse(invitation().toString() + "garbage", clock) }
    }

    @Test fun pairing_then_exact_bundle_review_and_confirm_can_be_repeated_without_start() {
        val fixture = Fixture()
        val store = Custody()
        val workspace = client(store, fixture)
        val grant = paired(workspace)
        assertEquals(grant.encode(), PersonalGrant.parse(grant.encode()).encode())
        assertEquals(first, workspace.project(grant.generation, PersonalOperation()).head)
        val selected = workspace.pull(grant.generation, first, latest = true, PersonalOperation())
        val repeat = workspace.pull(grant.generation, first, latest = true, PersonalOperation())
        assertArrayEquals(bytes, selected.bytes)
        assertEquals(selected.identity, repeat.identity)
        assertEquals(2, fixture.bundleReads)
        var installed = 0
        workspace.stage(selected.identity, PersonalOperation()) { assertEquals(0, installed) }
        workspace.confirm(selected.identity, PersonalOperation()) { installed++ }
        assertEquals(1, installed)
    }

    @Test fun newer_head_blocks_latest_approval_but_explicit_historic_revision_is_still_reviewable() {
        val fixture = Fixture()
        val workspace = client(Custody(), fixture)
        val grant = paired(workspace)
        val selected = workspace.pull(grant.generation, first, latest = true, PersonalOperation())
        fixture.head = second
        val failure = assertThrows(PersonalFailure::class.java) {
            workspace.confirm(selected.identity, PersonalOperation()) { fail("Changed head installed") }
        }
        assertEquals("HEAD_CHANGED", failure.reason)
        val older = workspace.pull(grant.generation, first, latest = false, PersonalOperation())
        workspace.confirm(older.identity, PersonalOperation()) { assertEquals(first, older.identity.descriptor) }
        assertNotEquals(selected.identity.context, older.identity.context)
    }

    @Test fun server_revocation_and_local_disconnect_fence_review_and_keep_no_local_token() {
        val fixture = Fixture()
        val store = Custody()
        val workspace = client(store, fixture)
        val grant = paired(workspace)
        val selected = workspace.pull(grant.generation, first, latest = true, PersonalOperation())
        fixture.revoked = true
        assertThrows(PersonalFailure::class.java) { workspace.confirm(selected.identity, PersonalOperation()) { fail("Revoked grant installed") } }
        fixture.revoked = false
        fixture.revokeStatus = 503
        fixture.onRevoke = { assertNull(store.current()) }
        assertFalse(workspace.disconnect(grant.generation, PersonalOperation()))
        assertNull(workspace.paired())
        val calls = fixture.authorizedRequests
        assertThrows(PersonalFailure::class.java) { workspace.confirm(selected.identity, PersonalOperation()) { fail("Disconnected grant installed") } }
        assertEquals(calls, fixture.authorizedRequests)
    }

    @Test fun changed_server_descriptor_wrong_bytes_and_transfer_cancellation_refuse_stage() {
        val fixture = Fixture()
        val workspace = client(Custody(), fixture)
        val grant = paired(workspace)
        fixture.advertised = identity.copy(certificateSha256 = "d".repeat(64))
        val calls = fixture.authorizedRequests
        assertEquals("SERVER_IDENTITY_CHANGED", assertThrows(PersonalFailure::class.java) {
            workspace.project(grant.generation, PersonalOperation())
        }.reason)
        assertEquals(calls, fixture.authorizedRequests)
        fixture.advertised = identity.copy(instanceId = "8".repeat(64))
        assertEquals("SERVER_IDENTITY_CHANGED", assertThrows(PersonalFailure::class.java) {
            workspace.project(grant.generation, PersonalOperation())
        }.reason)
        assertEquals(calls, fixture.authorizedRequests)
        fixture.advertised = identity
        fixture.downloaded = bytes.copyOf().also { it[0] = 1 }
        assertThrows(Exception::class.java) { workspace.pull(grant.generation, first, true, PersonalOperation()) }
        fixture.downloaded = bytes + byteArrayOf(1)
        assertThrows(Exception::class.java) { workspace.pull(grant.generation, first, true, PersonalOperation()) }
        fixture.downloaded = bytes
        val beforeTransfer = fixture.authorizedRequests
        fixture.afterDownload = { fixture.advertised = identity.copy(instanceId = "9".repeat(64)) }
        assertEquals("SERVER_IDENTITY_CHANGED", assertThrows(PersonalFailure::class.java) {
            workspace.pull(grant.generation, first, true, PersonalOperation())
        }.reason)
        assertEquals(beforeTransfer + 3, fixture.authorizedRequests) // descriptor, head, bundle only
        fixture.advertised = identity
        fixture.afterDownload = { fixture.revoked = true }
        assertEquals("HTTP_401", assertThrows(PersonalFailure::class.java) {
            workspace.pull(grant.generation, first, true, PersonalOperation())
        }.reason)
        fixture.revoked = false
        fixture.afterDownload = { fixture.changedDescriptor = first.copy(title = "Substitution") }
        assertEquals("PUBLICATION_CHANGED", assertThrows(PersonalFailure::class.java) {
            workspace.pull(grant.generation, first, true, PersonalOperation())
        }.reason)
        fixture.changedDescriptor = null
        val op = PersonalOperation()
        fixture.afterDownload = { op.cancel() }
        assertEquals("OPERATION_CANCELLED", assertThrows(PersonalFailure::class.java) {
            workspace.pull(grant.generation, first, true, op)
        }.reason)
    }

    @Test fun cancelling_pairing_after_durable_save_removes_only_its_generation() {
        val fixture = Fixture()
        val store = Custody()
        val workspace = client(store, fixture)
        val invite = PersonalInvitation.parse(invitation().toString(), clock)
        val op = PersonalOperation()
        val grant = workspace.pair(invite, op)
        assertEquals(grant.generation, op.pairingGeneration)
        assertTrue(workspace.cancelPairing(op))
        assertNull(store.current())
        assertTrue(fixture.revoked)
        val fresh = PersonalGrant(identity, project, "f".repeat(32), "e".repeat(32), "d".repeat(32), "9".repeat(64))
        store.pair(fresh, PersonalOperation())
        assertTrue(workspace.cancelPairing(op))
        assertEquals(fresh.generation, store.current()?.generation)
    }

    @Test fun cancellation_during_pairing_save_clears_and_revokes_the_issued_grant() {
        val fixture = Fixture()
        val store = Custody()
        val workspace = client(store, fixture)
        val op = PersonalOperation()
        store.afterPair = { op.cancel() }
        assertEquals("OPERATION_CANCELLED", assertThrows(PersonalFailure::class.java) {
            workspace.pair(PersonalInvitation.parse(invitation().toString(), clock), op)
        }.reason)
        assertNull(store.current())
        assertTrue(fixture.revoked)
    }

    @Test fun review_labels_the_actual_compared_installation_when_authored_base_is_absent() {
        val authored = "a".repeat(64)
        val active = "b".repeat(64)
        val prior = JSONObject().put("version", 2).put("revision", active)
        assertEquals("Active installed comparison · Version 2 · ${active.take(12)}",
            com.trollm.app.ui.reviewedBaseSummary(prior, publication = true, authoredBase = authored))
        val exact = JSONObject().put("version", 2).put("revision", authored)
        assertEquals("Authored comparison base · Version 2 · ${authored.take(12)}",
            com.trollm.app.ui.reviewedBaseSummary(exact, publication = true, authoredBase = authored))
        assertEquals("Installed comparison base · Version 2 · ${active.take(12)}",
            com.trollm.app.ui.reviewedBaseSummary(prior, publication = false, authoredBase = null))
        assertNull(com.trollm.app.ui.reviewedBaseSummary(null, publication = true, authoredBase = authored))
    }

    @Test fun authored_lineage_and_reader_are_part_of_the_review_binding() {
        val fixture = Fixture()
        val workspace = client(Custody(), fixture)
        val grant = paired(workspace)
        val selected = workspace.pull(grant.generation, first, true, PersonalOperation())
        val changed = first.copy(authoredBase = "8".repeat(64))
        assertNotEquals(first.contextFields, changed.contextFields)
        assertThrows(Exception::class.java) { PersonalDescriptor.parse(first.json().put("reader", "future"), project) }
        assertThrows(Exception::class.java) { workspace.stage(selected.identity.copy(descriptor = changed), PersonalOperation()) { fail("Changed lineage accepted") } }
    }

    @Test fun a_closed_operation_does_not_retain_or_use_a_socket() {
        val op = PersonalOperation()
        var closed = 0
        op.attach { closed++ }
        op.cancel()
        op.cancel()
        assertEquals(1, closed)
        assertThrows(PersonalFailure::class.java) { op.attach { closed++ } }
        assertEquals(2, closed)
    }
}
