package com.trollm.app

import android.content.pm.verify.domain.DomainVerificationUserState
import java.io.IOException
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.Base64
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

/** In-memory transport only. No identity provider, browser, real campaigns,
 * accounts or network. JWT-shaped test fixtures stand in for direct TLS and
 * a matching signature-verified owner response from the service. */
class BenchContributionTest {
    private var now = 1_800_000_000L
    private val owner = "owner-1"
    private val campaign = SummaryBenchmarkCampaign.create(
        SummaryBenchmarkBuild("2.5.2", 95, "b".repeat(40)),
        SummaryBenchmarkDevice(36, "arm64-v8a", 8192, BenchmarkHardware.capture("Example", "試験機 ٢", "Chip", null)),
        60_000,
    ).begin(SummaryBenchmarkCell(1, "granite33-2b-iq3_m", "T01"), BenchmarkMeasurements())
        .finish(BenchmarkOutcome.COMPLETED, "stop", BenchmarkMeasurements(elapsedMs = 54))
    private val review = BenchReview(campaign)
    private val base64 = Base64.getUrlEncoder().withoutPadding()
    private val storage = TestStore()
    private val requests = mutableListOf<Pair<BenchEndpoint, String?>>()
    private var subject = owner
    private var nonce = ""
    private var right = "approved"
    private var paused = false
    private var invited = true
    private var sendStatus = 200
    private var revision = 1
    private var receiptStatus = 200
    private var receiptError: String? = null
    private var published = false
    private var digest = review.selection.sha256
    private var mutateAccess: (JSONObject) -> Unit = {}
    private var mutateId: (JSONObject) -> Unit = {}
    private var mutateAccount: (JSONObject) -> Unit = {}

    private class TestStore : BenchCustody {
        val state = mutableMapOf<String, String>()
        var failVisit = false
        var failTransfers = false
        var failReceipts = false
        override fun transferIds() = state.keys.filter { it.startsWith("campaign.") }
            .map { it.removePrefix("campaign.") }.toSet()
        override fun read(key: String) = state[key]?.let(::JSONObject)
        override fun commit(key: String, value: JSONObject?) {
            if (key == "visit" && failVisit) throw IOException()
            if (key.startsWith("campaign.") && (failTransfers || failReceipts && value?.optJSONObject("receipt") != null)) {
                throw IOException()
            }
            if (value == null) state.remove(key) else state[key] = value.toString()
        }
    }

    private fun token(claims: JSONObject) =
        listOf("""{"alg":"RS256"}""", claims.toString(), "synthetic").joinToString(".") { base64.encodeToString(it.toByteArray()) }

    private fun claims(audience: String) = JSONObject().put("iss", BENCH_ISSUER).put("aud", audience)
        .put("azp", BENCH_CLIENT).put("sub", subject).put("exp", now + 300L).put("iat", now)

    private fun tokens() = JSONObject().put("token_type", "Bearer")
        .put("access_token", token(claims("trollm-camp-owner").put("typ", "Bearer").also(mutateAccess)))
        .put("id_token", token(claims(BENCH_CLIENT).put("nonce", nonce).put("auth_time", now).also(mutateId)))

    private fun access() = JSONObject().put("email", "person+one@example.org").put("subject", subject)
        .put("status", right).put("paused", paused).put("invited", invited).also(mutateAccount)

    private fun receipt() = JSONObject().put("id", "bbdd1dd8-9951-42ce-9798-4ada695e35bc")
        .put("revision", revision).put("status", if (published) "published" else "confirm").put("digest", "c".repeat(64))
        .put("expiresAt", if (published) JSONObject.NULL else (now + 604_800) * 1_000).put("sha256", digest)

    private fun client() = BenchContribution(storage, BenchWire { endpoint, token, body ->
        requests.add(endpoint to body?.toString(Charsets.UTF_8))
        assertEquals(endpoint == BenchEndpoint.TOKEN, token == null)
        when (endpoint) {
            BenchEndpoint.TOKEN -> BenchResponse(200, tokens())
            BenchEndpoint.ACCESS -> BenchResponse(200, access())
            BenchEndpoint.SEND -> {
                assertEquals(digestFromStore(), benchDigest(checkNotNull(body)))
                if (sendStatus == 0) throw IOException()
                BenchResponse(sendStatus, receipt())
            }
            BenchEndpoint.RECEIPT -> BenchResponse(receiptStatus, when {
                receiptStatus == 200 -> receipt()
                receiptError != null -> JSONObject().put("error", receiptError)
                else -> null
            })
        }
    }) { now }

    private fun digestFromStore() = storage.read("campaign.${campaign.id}")?.sourceString("pending")

    private fun query(url: String): Map<String, String> = url.substringAfter('?').split('&').associate {
        it.substringBefore('=') to URLDecoder.decode(it.substringAfter('='), "UTF-8")
    }

    private fun start(selection: BenchSelection? = review.selection): String {
        val url = client().begin(selection)
        val params = query(url)
        nonce = params.getValue("nonce")
        return "$BENCH_REDIRECT?state=${params.getValue("state")}&iss=$BENCH_ISSUER&code=synthetic-code"
    }

    private fun signIn() = client().accept(start())

    private fun expect(issue: BenchIssue, operation: () -> Unit) {
        val error = runCatching(operation).exceptionOrNull()
        assertTrue("Expected $issue, got $error", error is BenchFailure)
        assertEquals(issue, (error as BenchFailure).issue)
    }

    @Test fun browserReturnNeedsTheOrdinaryVerifiedReleaseAndEnabledLinks() {
        val verified = DomainVerificationUserState.DOMAIN_STATE_VERIFIED
        val ordinary = "com.trollm.app"
        assertTrue(verifiedBenchReturn(ordinary, true, true, verified))
        assertFalse(verifiedBenchReturn(ordinary, false, true, verified))
        assertFalse(verifiedBenchReturn(ordinary, true, false, verified))
        assertFalse(verifiedBenchReturn(ordinary, true, true, null))
        assertFalse(verifiedBenchReturn(ordinary, true, true, DomainVerificationUserState.DOMAIN_STATE_SELECTED))
        assertFalse(verifiedBenchReturn("com.trollm.app.preview", true, true, verified))
        assertFalse(verifiedBenchReturn("com.trollm.app.diagnostic.rc", true, true, verified))
    }

    @Test fun browserAndCodeExchangeAreSingleUseAndDoNotTransmitCampaignData() {
        val login = BenchAuthorization.start(now)
        val restored = BenchAuthorization.parse(login.json())
        val params = query(restored.url())
        assertTrue(restored.url().startsWith("$BENCH_ISSUER/protocol/openid-connect/auth?"))
        assertEquals("S256", params["code_challenge_method"])
        assertEquals("openid email", params["scope"])
        assertEquals(BENCH_CLIENT, params["client_id"])
        assertEquals(BENCH_REDIRECT, params["redirect_uri"])
        assertNotEquals(params["state"], params["nonce"])
        val form = query(restored.tokenRequest("sample").toString(Charsets.UTF_8))
        val verifier = form.getValue("code_verifier")
        assertEquals(params["code_challenge"], base64.encodeToString(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray())))
        assertFalse(restored.url().contains(verifier))
        assertFalse(form.containsKey("client_secret"))
        val link = start()
        assertTrue(requests.isEmpty())
        val account = client().accept(link)
        assertEquals(BenchRight.GRANTED, account.right)
        assertEquals("person+one@example.org", account.email)
        assertEquals(listOf(BenchEndpoint.TOKEN, BenchEndpoint.ACCESS), requests.map { it.first })
        assertTrue(requests.none { (_, body) -> body?.contains(campaign.id) == true || body?.contains("試験機") == true })
        assertTrue(storage.state.values.none { it.contains("synthetic-code") || it.contains("example.org") || it.contains("verifier") })
        assertEquals(review.selection, client().visit()!!.selection)
        expect(BenchIssue.AUTH) { client().accept(link) }
        assertEquals(2, requests.size)
    }

    @Test fun rejectsWrongOriginPathPortStateIssuerDuplicatesFragmentsAndExpiredCallbacksBeforeExchange() {
        val original = start()
        for (link in listOf(original.replace("https:", "http:"), original.replace(BENCH_HOST, "$BENCH_HOST.example"),
            original.replace(BENCH_HOST, "$BENCH_HOST:443"), original.replace("/auth/android", "/auth/android/"),
            original.replace("state=", "state=bad"), original.replace(BENCH_ISSUER, "https://example.org"),
            original.replace("&iss=$BENCH_ISSUER", ""), "$original&state=no", "$original&code=dup", "$original#token",
            "$original&error=denied", "$original&access_token=bad")) {
            expect(BenchIssue.AUTH) { client().accept(link) }
        }
        assertTrue(requests.isEmpty())
        val second = start()
        expect(BenchIssue.AUTH) { client().accept(original) }
        expect(BenchIssue.AUTH) { client().accept(second.replace("code=synthetic-code", "error=access_denied")) }
        expect(BenchIssue.AUTH) { client().accept(second) }
        val third = start()
        now += 600
        expect(BenchIssue.AUTH) { client().accept(third) }
        assertNull(client().visit()!!.login)
        assertEquals(review.selection, client().visit()!!.selection)
        assertTrue(requests.isEmpty())
    }

    @Test fun failedCloseInvalidatesAnOutstandingBrowserReturnEvenAfterProcessLoss() {
        val dir = java.nio.file.Files.createTempDirectory("bench-visit").toFile()
        val marker = dir.resolve("active")
        fun restored() = BenchContribution(BenchVisitCustody(marker, storage), BenchWire { _, _, _ ->
            fail("A cancelled browser return reached the network")
            error("unreachable")
        }) { now }
        try {
            val account = signIn()
            client().send(account, review) { campaign }
            val prior = client().transfer(campaign.id)
            assertNotNull(prior?.receipt)
            val params = query(restored().begin(review.selection))
            val link = "$BENCH_REDIRECT?state=${params.getValue("state")}&iss=$BENCH_ISSUER&code=synthetic-code"
            val active = restored()
            assertTrue(matchesBenchReturn(active.visit()?.login, link, now))
            assertEquals(36L, marker.length())
            assertFalse(marker.readText().contains(params.getValue("state")))
            storage.failVisit = true
            expect(BenchIssue.STORAGE) { active.close() }
            assertTrue("old encrypted entry should still exist", storage.state.containsKey("visit"))
            assertFalse(marker.exists())
            for (copy in listOf(active, restored())) {
                assertNull(copy.visit())
                expect(BenchIssue.AUTH) { copy.accept(link) }
                assertEquals(prior?.receipt?.id, copy.transfer(campaign.id)?.receipt?.id)
            }
            storage.failVisit = false
            assertNull(restored().visit())
            assertFalse(storage.state.containsKey("visit"))
            val fresh = restored()
            fresh.begin(review.selection)
            assertNotNull(restored().visit()?.login)
            expect(BenchIssue.AUTH) { fresh.accept(link) }
            val otherGeneration = marker.readText()
            fresh.begin(review.selection)
            marker.writeText(otherGeneration)
            assertNull(restored().visit())
        } finally {
            marker.delete()
            dir.delete()
        }
    }

    @Test fun onlyMatchingLiveBrowserReturnsMayNavigateAndNeverDisplaceAnEditor() {
        val first = start()
        val login = client().visit()!!.login
        assertTrue(matchesBenchReturn(login, first, now))
        assertTrue(matchesBenchReturn(login, first.replace("code=synthetic-code", "error=access_denied"), now))
        assertFalse(matchesBenchReturn(login, first, now + 600L))
        assertFalse(matchesBenchReturn(login, first.replace("state=", "state=no"), now))
        client().close()
        assertFalse(matchesBenchReturn(client().visit()?.login, first, now))
        val next = start()
        assertFalse(matchesBenchReturn(client().visit()?.login, first, now))
        client().accept(next)
        assertFalse(matchesBenchReturn(client().visit()?.login, next, now))
        assertTrue(mayNavigateToBench(AppPage.LIBRARY, restricted = false, busy = false))
        assertFalse(mayNavigateToBench(AppPage.LIBRARY, restricted = false, busy = true))
        assertFalse(mayNavigateToBench(AppPage.LIBRARY, restricted = true, busy = false))
        for (page in AppPage.entries - AppPage.LIBRARY) {
            assertFalse(mayNavigateToBench(page, restricted = false, busy = false))
        }
    }

    @Test fun identityChecksRequireNonceIssuerAudienceClientLifetimeAndVerifiedSubject() {
        for ((field, bad) in listOf("aud" to "other", "azp" to "other", "typ" to "ID", "exp" to (now + 301),
            "aud" to JSONArray(listOf("trollm-camp-owner", "other")), "sub" to "other", "iss" to "https://wrong.example")) {
            mutateAccess = { it.put(field, bad) }
            expect(BenchIssue.AUTH) { signIn() }
        }
        mutateAccess = { it.put("aud", JSONArray(listOf("trollm-camp-owner"))) }
        for ((field, bad) in listOf("nonce" to "other", "aud" to "other", "auth_time" to now - 600)) {
            mutateId = { it.put(field, bad) }
            expect(BenchIssue.AUTH) { signIn() }
        }
        assertFalse(requests.any { it.first == BenchEndpoint.ACCESS })
        mutateId = {}
        mutateAccount = { it.put("subject", "different") }
        expect(BenchIssue.AUTH) { signIn() }
        mutateAccount = { it.put("email", "me\u202e@example.org") }
        expect(BenchIssue.AUTH) { signIn() }
        mutateAccount = {}
        assertEquals(owner, signIn().token.subject)
        assertFalse(requests.any { it.first == BenchEndpoint.SEND })
    }

    @Test fun accessBeforePreparationChecksRightsAgainWhenSending() {
        val accessOnly = client().accept(start(null))
        assertNull(client().visit()!!.selection)
        expect(BenchIssue.CHANGED) { client().send(accessOnly, review) { campaign } }
        client().select(review.selection)
        right = "revoked"
        invited = false
        expect(BenchIssue.REJECTED) { client().send(accessOnly, review) { campaign } }
        right = "pending"
        assertEquals(BenchRight.PENDING, signIn().right)
        paused = true
        assertEquals(BenchRight.PAUSED, signIn().right)
        invited = true
        right = "approved"
        val granted = signIn()
        assertEquals(BenchRight.GRANTED, granted.right)
        now += 300
        expect(BenchIssue.AUTH) { client().send(granted, review) { campaign } }
        assertFalse(requests.any { it.first == BenchEndpoint.SEND })
    }

    @Test fun sendRequiresExactReviewedBytesCommittedPendingStateAndExplicitAction() {
        val account = signIn()
        expect(BenchIssue.CHANGED) { client().send(account, review) { campaign.copy(deadlineMs = 300_000) } }
        storage.failTransfers = true
        expect(BenchIssue.STORAGE) { client().send(account, review) { campaign } }
        storage.failTransfers = false
        assertFalse(requests.any { it.first == BenchEndpoint.SEND })
        val receipt = client().send(account, review) { campaign }
        assertEquals(review.exactJson, requests.single { it.first == BenchEndpoint.SEND }.second)
        assertEquals(receipt, client().transfer(campaign.id)!!.receipt)
        expect(BenchIssue.REJECTED) { client().send(account, review) { campaign } }
        assertEquals(1, requests.count { it.first == BenchEndpoint.SEND })
        client().forget(campaign.id)
        assertTrue(storage.state.isEmpty())
    }

    @Test fun lostResponseSurvivesRestartAndWrongAccountWithoutAutomaticReplay() {
        val original = signIn()
        sendStatus = 0
        expect(BenchIssue.UNCONFIRMED) { client().send(original, review) { campaign } }
        assertEquals(review.selection.sha256, digestFromStore())
        subject = "owner-2"
        val wrong = signIn()
        expect(BenchIssue.WRONG_ACCOUNT) { client().reconcile(wrong, review.selection) }
        expect(BenchIssue.WRONG_ACCOUNT) { client().send(wrong, review) { campaign } }
        assertFalse(requests.any { it.first == BenchEndpoint.RECEIPT })
        subject = owner
        val same = signIn()
        expect(BenchIssue.UNCONFIRMED) { client().send(same, review) { campaign } }
        val receipt = client().reconcile(same, review.selection)
        assertEquals(review.selection.sha256, receipt.sha256)
        val lookup = JSONObject(requests.single { it.first == BenchEndpoint.RECEIPT }.second!!)
        assertEquals(setOf("sha256"), JsonValues.keys(lookup))
        assertEquals(receipt.sha256, lookup.sourceString("sha256"))
        assertNull(client().transfer(campaign.id)?.pending)
        assertEquals(1, requests.count { it.first == BenchEndpoint.SEND })
    }

    @Test fun unconfirmedReceiptRequiresLookupAndOnlyExplicitResendAfterAbsence() {
        val account = signIn()
        digest = "0".repeat(64)
        expect(BenchIssue.UNCONFIRMED) { client().send(account, review) { campaign } }
        expect(BenchIssue.UNCONFIRMED) { client().reconcile(account, review.selection) }
        receiptStatus = 404
        expect(BenchIssue.UNCONFIRMED) { client().reconcile(account, review.selection) }
        receiptError = "not_found"
        expect(BenchIssue.UNCONFIRMED) { client().reconcile(account, review.selection) }
        expect(BenchIssue.UNCONFIRMED) { client().send(account, review) { campaign } }
        receiptError = "receipt_not_found"
        expect(BenchIssue.MISSING) { client().reconcile(account, review.selection) }
        assertEquals(1, requests.count { it.first == BenchEndpoint.SEND })
        subject = "other"
        expect(BenchIssue.WRONG_ACCOUNT) { client().send(signIn(), review) { campaign } }
        subject = owner
        digest = review.selection.sha256
        client().send(signIn(), review) { campaign }
        assertEquals(2, requests.count { it.first == BenchEndpoint.SEND })
    }

    @Test fun overdueAcknowledgementNeedsExactOwnerScopedAbsenceBeforeAnExplicitResend() {
        val prior = client().send(signIn(), review) { campaign }
        assertEquals((now + 604_800) * 1_000, prior.expiresAt)
        assertFalse(prior.dueForCheck(now * 1_000))
        now += 604_801
        assertTrue(client().transfer(campaign.id)!!.receipt!!.dueForCheck(now * 1_000))
        subject = "owner-2"
        expect(BenchIssue.WRONG_ACCOUNT) { client().reconcile(signIn(), review.selection) }
        assertFalse(requests.any { it.first == BenchEndpoint.RECEIPT })
        subject = owner
        val same = signIn()
        val state = BenchScreenState(open = true, review = review, account = same, transfer = client().transfer(campaign.id))
        assertTrue(state.canCheckReceipt)
        assertFalse(state.canSend)
        receiptStatus = 404
        receiptError = "not_found"
        expect(BenchIssue.UNCONFIRMED) { client().reconcile(same, review.selection) }
        assertEquals(prior, client().transfer(campaign.id)?.receipt)
        expect(BenchIssue.REJECTED) { client().send(same, review) { campaign } }
        receiptError = "receipt_not_found"
        expect(BenchIssue.MISSING) { client().reconcile(same, review.selection) }
        assertEquals(BenchTransfer(same.token.owner, null, null), client().transfer(campaign.id))
        assertTrue(state.copy(transfer = client().transfer(campaign.id), issue = BenchIssue.MISSING).canSend)
        assertEquals(1, requests.count { it.first == BenchEndpoint.SEND })
        client().send(same, review) { campaign }
        assertEquals(2, requests.count { it.first == BenchEndpoint.SEND })
    }

    @Test fun lookupAfterTheOriginalDeadlineCanConfirmPublicationInsteadOfReleasingTheDigest() {
        val prior = client().send(signIn(), review) { campaign }
        now += 604_801
        published = true
        val same = signIn()
        val refreshed = client().reconcile(same, review.selection)
        assertEquals(prior.copy(expiresAt = null), refreshed)
        assertFalse(refreshed.dueForCheck(now * 1_000))
        assertEquals(refreshed, client().transfer(campaign.id)?.receipt)
        expect(BenchIssue.REJECTED) { client().send(same, review) { campaign } }
        assertEquals(1, requests.count { it.first == BenchEndpoint.SEND })
    }

    @Test fun interruptedDeletionReconcilesOnlyConfirmedAbsentCampaignsAndRetriesFailedCleanup() {
        val account = signIn()
        sendStatus = 0
        expect(BenchIssue.UNCONFIRMED) { client().send(account, review) { campaign } }
        val survivor = java.util.UUID.randomUUID().toString()
        val pending = client().transfer(campaign.id)!!
        storage.commit("campaign.$survivor", pending.json())
        // Existing or unreadable campaign directories never lose protection.
        client().forgetMissing { false }
        assertEquals(pending, client().transfer(campaign.id))
        assertEquals(review.selection, client().visit()?.selection)
        storage.failTransfers = true
        expect(BenchIssue.STORAGE) { client().forgetMissing { it == campaign.id } }
        assertNull(client().visit())
        assertEquals(pending, client().transfer(campaign.id))
        storage.failTransfers = false
        client().forgetMissing { it == campaign.id }
        assertNull(client().transfer(campaign.id))
        assertEquals(pending, client().transfer(survivor))
        assertEquals(1, requests.count { it.first == BenchEndpoint.SEND })
    }

    @Test fun failedLocalReceiptWriteKeepsPendingBindingAndCanBeRecoveredAfterExpiryOfInvitation() {
        val account = signIn()
        storage.failReceipts = true
        expect(BenchIssue.STORAGE) { client().send(account, review) { campaign } }
        storage.failReceipts = false
        invited = false
        right = "expired"
        val later = signIn()
        assertEquals(BenchRight.EXPIRED, later.right)
        assertEquals(review.selection.sha256, client().reconcile(later, review.selection).sha256)
        assertEquals(1, requests.count { it.first == BenchEndpoint.SEND })
    }

    @Test fun extendedCampaignKeepsItsPreviousReceiptUntilTheNewBodyIsConfirmed() {
        val account = signIn()
        val first = client().send(account, review) { campaign }
        val longer = campaign.begin(SummaryBenchmarkCell(2, "qwen35-2b-q4_0", "T01"), BenchmarkMeasurements())
            .finish(BenchmarkOutcome.TIMEOUT, null, BenchmarkMeasurements(elapsedMs = 61_000))
        val later = BenchReview(longer)
        assertNotEquals(first.sha256, later.selection.sha256)
        expect(BenchIssue.CHANGED) { client().send(account, later) { longer } }
        client().select(later.selection)
        sendStatus = 0
        expect(BenchIssue.UNCONFIRMED) { client().send(account, later) { longer } }
        assertEquals(first, client().transfer(campaign.id)?.receipt)
        assertEquals(later.selection.sha256, client().transfer(campaign.id)?.pending)
        receiptStatus = 401
        expect(BenchIssue.AUTH) { client().reconcile(account, later.selection) }
        assertEquals(first, client().transfer(campaign.id)?.receipt)
        val next = client().accept(start(later.selection))
        assertEquals(2, requests.count { it.first == BenchEndpoint.SEND })
        receiptStatus = 200
        revision = 2
        digest = later.selection.sha256
        val confirmed = client().reconcile(next, later.selection)
        assertEquals(2, confirmed.revision)
        assertEquals(first.id, confirmed.id)
        assertEquals(confirmed, client().transfer(campaign.id)?.receipt)
        assertNull(client().transfer(campaign.id)?.pending)
        assertEquals(2, requests.count { it.first == BenchEndpoint.SEND })
    }

    @Test fun visibleSendRequiresCurrentAuthorityAndAnUnsentReviewedRevision() {
        val account = signIn()
        val state = BenchScreenState(open = true, review = review, account = account)
        assertTrue(state.canSend)
        assertFalse(state.copy(account = null).canSend)
        assertFalse(state.copy(review = null).canSend)
        assertFalse(state.copy(open = false).canSend)
        assertFalse(state.copy(waitingForBrowser = true).canSend)
        assertFalse(state.copy(issue = BenchIssue.REJECTED).canSend)
        assertFalse(state.copy(action = BenchAction.SEND).canSend)
        assertFalse(state.copy(issue = BenchIssue.STORAGE).canSend)
        assertFalse(state.copy(transfer = BenchTransfer("e".repeat(64), null, null)).canSend)
        assertFalse(state.copy(transfer = BenchTransfer(account.token.owner, review.selection.sha256, null)).canSend)
        val received = client().send(account, review) { campaign }
        assertFalse(state.copy(transfer = BenchTransfer(account.token.owner, null, received)).canSend)
    }
}
