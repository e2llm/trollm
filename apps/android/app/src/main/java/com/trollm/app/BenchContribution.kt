package com.trollm.app

import org.json.JSONObject

private val digestPattern = Regex("[0-9a-f]{64}")
private val receiptPattern = Regex("[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

internal data class BenchSelection(val campaignId: String, val sha256: String) {
    init { require(validCampaignId(campaignId) && sha256.matches(digestPattern)) }
    fun json() = JSONObject().put("campaignId", campaignId).put("sha256", sha256)

    companion object {
        fun parse(value: JSONObject) = BenchSelection(value.sourceString("campaignId"), value.sourceString("sha256"))
    }
}

/** Preview and transfer are projections of one immutable journal snapshot.
 * Never include the replies directory or re-serialize the preview to send it. */
internal class BenchReview(val campaign: SummaryBenchmarkCampaign) {
    private val bytes = campaign.exportBytes()
    val selection = BenchSelection(campaign.id, benchDigest(bytes))
    val exactJson = bytes.toString(Charsets.UTF_8)

    fun verifiedBody(current: SummaryBenchmarkCampaign): ByteArray {
        if (!current.exportBytes().contentEquals(bytes)) throw BenchFailure(BenchIssue.CHANGED)
        return bytes.copyOf()
    }
}

internal data class BenchComparison(val matches: Int, val selectedMs: Long, val otherMs: Long)

internal fun compareBenchmarks(selected: SummaryBenchmarkCampaign, other: SummaryBenchmarkCampaign): BenchComparison {
    fun times(campaign: SummaryBenchmarkCampaign) = campaign.attempts.mapNotNull { attempt ->
        val elapsed = attempt.measurements.elapsedMs
        if (attempt.outcome == BenchmarkOutcome.COMPLETED && elapsed != null) attempt.cell to elapsed else null
    }.toMap()
    val first = times(selected)
    val second = times(other)
    val shared = first.keys.intersect(second.keys)
    return BenchComparison(shared.size, shared.sumOf(first::getValue), shared.sumOf(second::getValue))
}

internal data class BenchReceipt(val id: String, val revision: Int, val sha256: String, val expiresAt: Long?) {
    init {
        require(id.matches(receiptPattern) && revision > 0 && sha256.matches(digestPattern))
        require(expiresAt == null || expiresAt > 0)
    }

    // Local time can only suggest a lookup. Publication can have cleared
    // the expiry, and a clock change is never permission to resend.
    fun dueForCheck(nowMs: Long) = expiresAt != null && nowMs >= expiresAt

    fun json() = JSONObject().put("id", id).put("revision", revision).put("sha256", sha256)
        .put("expiresAt", expiresAt ?: JSONObject.NULL)

    companion object {
        fun read(value: JSONObject) = BenchReceipt(value.sourceString("id"), Math.toIntExact(value.benchInteger("revision")),
            value.sourceString("sha256"), if (value.isNull("expiresAt")) null else value.benchInteger("expiresAt"))

        fun fromServer(value: JSONObject, expected: String): BenchReceipt {
            require(value.sourceString("digest").matches(digestPattern))
            require(value.sourceString("status") in setOf("confirm", "moderation", "rejected", "publishing", "published"))
            require(value.has("expiresAt"))
            return read(value).also { require(it.sha256 == expected) }
        }
    }
}

/** Persist the owner's binding before sending. A lost response, process death
 * or failed receipt write requires an explicit lookup under the same owner.
 * An earlier successful receipt survives a missing response to a revision. */
internal data class BenchTransfer(val owner: String, val pending: String?, val receipt: BenchReceipt?) {
    init { require(owner.matches(digestPattern) && (pending == null || pending.matches(digestPattern))) }

    fun ensureOwner(token: BenchToken) {
        if (owner != token.owner) throw BenchFailure(BenchIssue.WRONG_ACCOUNT)
    }

    fun json(): JSONObject = JSONObject().put("owner", owner).put("pending", pending ?: JSONObject.NULL)
        .put("receipt", receipt?.json() ?: JSONObject.NULL)

    companion object {
        fun parse(value: JSONObject) = BenchTransfer(
            value.sourceString("owner"),
            value.get("pending").takeUnless { it === JSONObject.NULL } as String?,
            value.get("receipt").takeUnless { it === JSONObject.NULL }?.let { BenchReceipt.read(it as JSONObject) },
        )
    }
}

internal class BenchVisit(val selection: BenchSelection?, val login: BenchAuthorization? = null) {
    fun json() = JSONObject().put("selection", selection?.json() ?: JSONObject.NULL).put("login", login?.json() ?: JSONObject.NULL)

    companion object {
        fun parse(value: JSONObject) = BenchVisit(
            value.get("selection").takeUnless { it === JSONObject.NULL }?.let { BenchSelection.parse(it as JSONObject) },
            value.get("login").takeUnless { it === JSONObject.NULL }?.let { BenchAuthorization.parse(it as JSONObject) },
        )
    }
}

internal interface BenchCustody {
    fun transferIds(): Set<String>
    fun read(key: String): JSONObject?
    fun commit(key: String, value: JSONObject?)
}

internal class BenchResponse(val status: Int, val body: JSONObject? = null) {
    // A generic proxy response or a disabled route cannot resolve a pending
    // transfer. Only a specific owner-scoped lookup can establish absence.
    val error get() = body?.takeIf { it.length() == 1 }?.opt("error") as? String
}

internal fun interface BenchWire {
    fun request(endpoint: BenchEndpoint, token: BenchToken?, body: ByteArray?): BenchResponse
}

/** This coordinator runs serially on a background dispatcher. Its only
 * measurement-writing operation is send(), reached from Send privately.
 * Opening a campaign, checking access and checking a receipt never upload it. */
internal class BenchContribution(
    private val store: BenchCustody,
    private val wire: BenchWire,
    private val now: () -> Long = { System.currentTimeMillis() / 1_000 },
) {
    fun visit() = storage { store.read("visit")?.let(BenchVisit::parse) }
    fun transfer(id: String) = storage { store.read(key(id))?.let(BenchTransfer::parse) }

    private fun key(id: String): String {
        require(validCampaignId(id))
        return "campaign.$id"
    }

    private fun <T> storage(block: () -> T): T = try {
        block()
    } catch (_: Exception) {
        throw BenchFailure(BenchIssue.STORAGE)
    }

    private fun saveVisit(visit: BenchVisit?) = storage { store.commit("visit", visit?.json()) }
    private fun saveTransfer(id: String, transfer: BenchTransfer?) = storage { store.commit(key(id), transfer?.json()) }

    fun select(selection: BenchSelection?) = saveVisit(BenchVisit(selection))
    fun close() = saveVisit(null)
    fun forget(id: String) {
        if (visit()?.selection?.campaignId == id) close()
        saveTransfer(id, null)
    }

    /** Process loss can split local deletion from encrypted record cleanup.
     * Unreadable or unresolved journals keep their original retry protection. */
    fun forgetMissing(absent: (String) -> Boolean) {
        val ids = storage { store.transferIds() } + setOfNotNull(visit()?.selection?.campaignId)
        for (id in ids) {
            if (validCampaignId(id) && absent(id)) forget(id)
        }
    }

    fun begin(selection: BenchSelection?): String {
        val login = BenchAuthorization.start(now())
        saveVisit(BenchVisit(selection, login))
        return login.url()
    }

    /** Consume the stored transaction before exchange. This survives process
     * recreation and prevents replay, including a denial or lost token reply. */
    fun accept(link: String): BenchAccount {
        val visit = visit()
        val login = visit?.login ?: throw BenchFailure(BenchIssue.AUTH)
        if (!login.live(now())) {
            select(visit.selection)
            throw BenchFailure(BenchIssue.AUTH)
        }
        val code = try { login.code(link, now()) } catch (_: Exception) { throw BenchFailure(BenchIssue.AUTH) }
        select(visit.selection)
        if (code == null) throw BenchFailure(BenchIssue.AUTH)
        val response = wire.request(BenchEndpoint.TOKEN, null, login.tokenRequest(code))
        val token = try {
            require(response.status == 200)
            login.token(checkNotNull(response.body), now())
        } catch (_: Exception) {
            throw BenchFailure(BenchIssue.AUTH)
        }
        return access(token)
    }

    private fun access(token: BenchToken): BenchAccount {
        requireLive(token)
        val response = wire.request(BenchEndpoint.ACCESS, token, null)
        if (response.status >= 500) throw BenchFailure(BenchIssue.NETWORK)
        return try {
            require(response.status == 200)
            BenchAccount(token, checkNotNull(response.body))
        } catch (_: Exception) {
            throw BenchFailure(BenchIssue.AUTH)
        }
    }

    private fun requireLive(token: BenchToken) {
        if (!token.live(now())) throw BenchFailure(BenchIssue.AUTH)
    }

    private fun requireSelection(selection: BenchSelection) {
        val visit = visit()
        if (visit?.selection != selection || visit.login != null) throw BenchFailure(BenchIssue.CHANGED)
    }

    fun send(account: BenchAccount, review: BenchReview, readCurrent: () -> SummaryBenchmarkCampaign): BenchReceipt {
        val selected = review.selection
        val id = selected.campaignId
        requireSelection(selected)
        val previous = transfer(id)
        previous?.ensureOwner(account.token)
        if (previous?.pending != null) throw BenchFailure(BenchIssue.UNCONFIRMED)
        if (previous?.receipt?.sha256 == selected.sha256) throw BenchFailure(BenchIssue.REJECTED)
        if (account.right != BenchRight.GRANTED) throw BenchFailure(BenchIssue.REJECTED)
        val checked = access(account.token)
        if (checked.email != account.email) throw BenchFailure(BenchIssue.WRONG_ACCOUNT)
        if (checked.right != BenchRight.GRANTED) throw BenchFailure(BenchIssue.REJECTED)
        val body = review.verifiedBody(storage(readCurrent))
        requireLive(account.token)
        val pending = BenchTransfer(account.token.owner, selected.sha256, previous?.receipt)
        saveTransfer(id, pending)
        val response = try {
            wire.request(BenchEndpoint.SEND, account.token, body)
        } catch (_: Exception) {
            throw BenchFailure(BenchIssue.UNCONFIRMED)
        }
        // A gateway error, malformed success or non-durable local receipt
        // cannot prove rejection. Even a denied retry must reconcile first.
        if (response.status in listOf(400, 401, 403, 409, 413, 422, 429) && !response.error.isNullOrBlank()) {
            saveTransfer(id, pending.copy(pending = null))
            throw BenchFailure(if (response.status == 401) BenchIssue.AUTH else BenchIssue.REJECTED)
        }
        return record(id, pending, selected.sha256, response)
    }

    fun reconcile(account: BenchAccount, selection: BenchSelection): BenchReceipt {
        requireSelection(selection)
        val id = selection.campaignId
        val transfer = transfer(id) ?: throw BenchFailure(BenchIssue.MISSING)
        transfer.ensureOwner(account.token)
        val hash = transfer.pending ?: transfer.receipt?.sha256 ?: throw BenchFailure(BenchIssue.MISSING)
        requireLive(account.token)
        val request = JSONObject().put("sha256", hash).toString().toByteArray()
        val response = wire.request(BenchEndpoint.RECEIPT, account.token, request)
        if (response.status == 401) throw BenchFailure(BenchIssue.AUTH)
        if (response.status == 404 && response.error == "receipt_not_found") {
            // A missing revision never erases its predecessor. A missing
            // confirmed receipt releases that digest only, retaining the
            // same owner binding for any subsequent explicit send.
            saveTransfer(id, if (transfer.pending != null) transfer.copy(pending = null) else transfer.copy(receipt = null))
            throw BenchFailure(BenchIssue.MISSING)
        }
        return record(id, transfer, hash, response)
    }

    private fun record(id: String, transfer: BenchTransfer, hash: String, response: BenchResponse): BenchReceipt {
        val receipt = try {
            require(response.status == 200)
            BenchReceipt.fromServer(checkNotNull(response.body), hash)
        } catch (_: Exception) {
            throw BenchFailure(BenchIssue.UNCONFIRMED)
        }
        saveTransfer(id, transfer.copy(pending = null, receipt = receipt))
        return receipt
    }
}
