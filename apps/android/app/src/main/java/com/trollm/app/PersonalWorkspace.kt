package com.trollm.app

import java.net.URI
import java.nio.ByteBuffer
import java.security.SecureRandom
import java.time.Instant
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference
import org.json.JSONObject
import org.json.JSONTokener

private const val API = "/api/personal/v1"
private val projectIdPattern = Regex("personal-[a-f0-9]{32}")
internal fun personalFlowId(value: String?): Boolean = value != null && projectIdPattern.matches(value)
private val digestPattern = Regex("[a-f0-9]{64}")
private val grantIdPattern = Regex("[a-f0-9]{32}")
private val invitationCodePattern = Regex("[A-Z2-7]{16}")

internal class PersonalFailure(val reason: String) : IllegalStateException(reason)

internal fun personalOrigin(value: String): String {
    val uri = URI(value)
    require(uri.scheme == "https" && uri.host != null && uri.rawUserInfo == null && uri.rawQuery == null &&
        uri.rawFragment == null && uri.rawPath in setOf("", "/") && (uri.port == -1 || uri.port in 1..65535))
    val host = uri.host.lowercase(Locale.ROOT)
    val port = if (uri.port == -1 || uri.port == 443) "" else ":${uri.port}"
    return "https://$host$port"
}

internal data class PersonalIdentity(
    val origin: String,
    val instanceId: String,
    val certificateSha256: String?,
    val publicKeySha256: String?,
) {
    init {
        require(personalOrigin(origin) == origin && digestPattern.matches(instanceId))
        require((certificateSha256 == null) != (publicKeySha256 == null))
        require(digestPattern.matches(checkNotNull(certificateSha256 ?: publicKeySha256)))
    }
}

internal class PersonalInvitation(
    val identity: PersonalIdentity,
    val projectId: String,
    val code: String,
    val expiresAt: Long,
) {
    init { require(projectIdPattern.matches(projectId) && invitationCodePattern.matches(code)) }
    fun requireLive(now: Long) {
        if (expiresAt <= now || expiresAt - now > 300) throw PersonalFailure("INVITATION_EXPIRED")
    }
    override fun toString() = "Personal invitation"

    companion object {
        fun parse(input: String, now: Long): PersonalInvitation {
            require(input.length in 1..4096)
            val value = parseObject(input)
            fields(value, "origin", "instanceId", "certificateSha256", "publicKeySha256", "code", "expiresAt", "projectId")
            return PersonalInvitation(
                parseIdentity(value), value.sourceString("projectId"), value.sourceString("code"),
                integer(value, "expiresAt", Long.MAX_VALUE),
            ).also { it.requireLive(now) }
        }
    }
}

internal class PersonalGrant(
    val identity: PersonalIdentity,
    val projectId: String,
    val grantId: String,
    val deviceId: String,
    val generation: String,
    val token: String,
) {
    init {
        require(projectIdPattern.matches(projectId) && grantIdPattern.matches(grantId) &&
            grantIdPattern.matches(deviceId) && grantIdPattern.matches(generation) && digestPattern.matches(token))
    }
    override fun toString() = "Personal workspace authorization"

    fun encode(): String = JSONObject()
        .put("origin", identity.origin).put("instanceId", identity.instanceId)
        .put("certificateSha256", identity.certificateSha256 ?: JSONObject.NULL)
        .put("publicKeySha256", identity.publicKeySha256 ?: JSONObject.NULL)
        .put("projectId", projectId).put("grantId", grantId).put("deviceId", deviceId)
        .put("generation", generation).put("token", token).toString()

    companion object {
        fun parse(input: String): PersonalGrant {
            require(input.length <= 4096)
            val value = parseObject(input)
            fields(value, "origin", "instanceId", "certificateSha256", "publicKeySha256", "projectId", "grantId", "deviceId", "generation", "token")
            return PersonalGrant(parseIdentity(value), value.sourceString("projectId"), value.sourceString("grantId"),
                value.sourceString("deviceId"), value.sourceString("generation"), value.sourceString("token"))
        }
    }
}

internal data class PersonalDescriptor(
    val projectId: String,
    val version: Long,
    val title: String,
    val revision: String,
    val archiveSha256: String,
    val flowSha256: String,
    val byteSize: Int,
    val parent: String?,
    val authoredBase: String?,
    val reader: String,
) {
    init {
        require(projectIdPattern.matches(projectId) && version in 1..UInt.MAX_VALUE.toLong())
        require(title.isNotBlank() && title.toByteArray(Charsets.UTF_8).size <= 512)
        require(listOf(revision, archiveSha256, flowSha256).all(digestPattern::matches))
        require(byteSize in 1..MAX_EDITOR_ARCHIVE_BYTES && reader == "trollm.editor.text.v1")
        require(listOfNotNull(parent, authoredBase).all { digestPattern.matches(it) && it != revision })
    }
    val contextFields get() = listOf(projectId, version.toString(), MorayPortable.sha(title.toByteArray(Charsets.UTF_8)),
        revision, archiveSha256, flowSha256, byteSize.toString(), parent.orEmpty(), authoredBase.orEmpty(), reader)

    companion object {
        fun parse(value: JSONObject, projectId: String): PersonalDescriptor {
            fields(value, "projectId", "version", "title", "revision", "archiveSha256", "flowSha256", "byteSize", "parent", "authoredBase", "reader")
            return PersonalDescriptor(value.sourceString("projectId"), integer(value, "version", UInt.MAX_VALUE.toLong()),
                value.sourceString("title"), value.sourceString("revision"), value.sourceString("archiveSha256"),
                value.sourceString("flowSha256"), integer(value, "byteSize", MAX_EDITOR_ARCHIVE_BYTES.toLong()).toInt(),
                optionalString(value, "parent"), optionalString(value, "authoredBase"), value.sourceString("reader")).also { require(it.projectId == projectId) }
        }
    }
}

internal data class PersonalProject(val head: PersonalDescriptor, val revisions: List<PersonalDescriptor>) {
    companion object {
        fun parse(value: JSONObject, projectId: String): PersonalProject {
            fields(value, "head", "revisions")
            val head = PersonalDescriptor.parse(value.getJSONObject("head"), projectId)
            val rows = value.getJSONArray("revisions")
            require(rows.length() in 1..64)
            val revisions = List(rows.length()) { PersonalDescriptor.parse(rows.getJSONObject(it), projectId) }
            require(revisions.map { it.revision }.distinct().size == revisions.size && revisions.any { it == head })
            return PersonalProject(head, revisions)
        }
    }
}

/** A generation fence shared between cancellation and transport. No sockets are reused across operations. */
internal class PersonalOperation {
    private val cancelled = AtomicBoolean()
    private val socket = AtomicReference<(() -> Unit)?>(null)
    private val pairing = AtomicReference<Pair<String, String>?>(null)
    val pairingGeneration: String? get() = pairing.get()?.first
    val pairingDevice: String? get() = pairing.get()?.second
    fun pairing(generation: String, device: String) { check(pairing.compareAndSet(null, generation to device)) }
    fun requireLive() {
        if (cancelled.get() || Thread.currentThread().isInterrupted) throw PersonalFailure("OPERATION_CANCELLED")
    }
    fun attach(disconnect: () -> Unit) {
        check(socket.compareAndSet(null, disconnect))
        if (cancelled.get()) { socket.getAndSet(null)?.invoke(); requireLive() }
    }
    fun detach(disconnect: () -> Unit) { socket.compareAndSet(disconnect, null) }
    fun cancel() { cancelled.set(true); socket.getAndSet(null)?.invoke() }
}

internal data class PersonalResponse(val status: Int, val headers: Map<String, String>, val bytes: ByteArray)
internal fun interface PersonalWire {
    fun request(identity: PersonalIdentity, method: String, path: String, grant: PersonalGrant?, body: ByteArray?,
        limit: Int, operation: PersonalOperation): PersonalResponse
}

/** Durable selection must be checked again under the same lock as local confirmation. */
internal interface PersonalCustody {
    fun current(): PersonalGrant?
    fun requiresRemoval(): Boolean = false
    fun pair(grant: PersonalGrant, operation: PersonalOperation)
    fun clear(expectedGeneration: String): PersonalGrant?
    fun <T> withGrant(generation: String, action: (PersonalGrant) -> T): T
}

internal data class PersonalReviewIdentity(val descriptor: PersonalDescriptor, val generation: String, val latest: Boolean, val context: String)
internal data class PersonalTransfer(val identity: PersonalReviewIdentity, val bytes: ByteArray)

internal class PersonalWorkspace(
    private val custody: PersonalCustody,
    private val wire: PersonalWire,
    private val now: () -> Long = { Instant.now().epochSecond },
    private val randomId: () -> String = { secureHexId() },
) {
    fun paired(): PersonalGrant? = custody.current()
    fun requiresRemoval(): Boolean = custody.requiresRemoval()

    fun pair(invitation: PersonalInvitation, operation: PersonalOperation): PersonalGrant {
        check(custody.current() == null)
        invitation.requireLive(now())
        status(invitation.identity, operation)
        invitation.requireLive(now())
        val device = randomId()
        val generation = randomId()
        operation.pairing(generation, device)
        val body = JSONObject().put("code", invitation.code).put("deviceId", device).toString().toByteArray(Charsets.UTF_8)
        val result = json(request(invitation.identity, "POST", "/pairings/redeem", null, body, 4096, operation, 200).bytes)
        fields(result, "projectId", "grantId", "token")
        val grant = PersonalGrant(invitation.identity, result.sourceString("projectId"), result.sourceString("grantId"),
            device, generation, result.sourceString("token"))
        var persisted = false
        try {
            require(grant.projectId == invitation.projectId)
            invitation.requireLive(now())
            custody.pair(grant, operation)
            persisted = true
            operation.requireLive()
        }
        catch (failure: Exception) {
            // If cancellation wins after the local write, clear that exact generation.
            // A concurrent cancellation may already own its revocation.
            val cleared = runCatching { custody.clear(generation) }
            if (!persisted || cleared.getOrNull() != null || cleared.isFailure && custody.requiresRemoval()) {
                runCatching { revoke(grant, PersonalOperation()) }
            }
            if (custody.requiresRemoval()) throw PersonalFailure("LOCAL_PAIRING_CLEAR_FAILED")
            throw failure
        }
        return grant
    }

    /** Cancellation can race the last durable pairing write and the UI callback.
     * Clean up only the generation issued by the canceled operation. */
    fun cancelPairing(operation: PersonalOperation): Boolean {
        operation.cancel()
        val generation = operation.pairingGeneration ?: return true
        val grant = try { clearForDisconnect(generation, PersonalOperation()) }
        catch (failure: PersonalFailure) {
            if (failure.reason == "GRANT_CHANGED") return true
            throw failure
        } ?: return true
        return runCatching { revoke(grant, PersonalOperation()) }.isSuccess
    }

    fun project(generation: String, operation: PersonalOperation): PersonalProject {
        val grant = active(generation, operation)
        return project(grant, operation)
    }

    fun pull(generation: String, descriptor: PersonalDescriptor, latest: Boolean, operation: PersonalOperation): PersonalTransfer {
        val grant = active(generation, operation)
        require(descriptor.projectId == grant.projectId)
        recheck(grant, descriptor, latest, operation)
        val path = revisionPath(grant, descriptor.revision) + "/bundle"
        val response = authenticated(grant, "GET", path, descriptor.byteSize, operation)
        require(response.headers["content-type"]?.substringBefore(';') == "application/octet-stream")
        response.headers["content-length"]?.let { require(it.toLongOrNull() == descriptor.byteSize.toLong()) }
        BundleInput.verifyPublication(response.bytes, descriptor.byteSize.toLong(), descriptor.archiveSha256, MAX_EDITOR_ARCHIVE_BYTES)
        recheck(grant, descriptor, latest, operation)
        val identity = PersonalReviewIdentity(descriptor, grant.generation, latest, reviewContext(grant, descriptor, latest))
        return PersonalTransfer(identity, response.bytes)
    }

    /** Stage and confirm callbacks run only under the current local grant fence. */
    fun <T> stage(identity: PersonalReviewIdentity, operation: PersonalOperation, action: () -> T): T =
        custody.withGrant(identity.generation) { grant ->
            operation.requireLive()
            require(reviewContext(grant, identity.descriptor, identity.latest) == identity.context)
            operation.requireLive()
            action()
        }

    fun <T> confirm(identity: PersonalReviewIdentity, operation: PersonalOperation, action: () -> T): T {
        val grant = active(identity.generation, operation)
        recheck(grant, identity.descriptor, identity.latest, operation)
        return stage(identity, operation, action)
    }

    /** Clear the local authorization first. A failed network revoke leaves no local bearer. */
    fun disconnect(generation: String, operation: PersonalOperation): Boolean {
        val grant = clearForDisconnect(generation, operation) ?: return true
        return runCatching { revoke(grant, operation) }.isSuccess
    }

    private fun clearForDisconnect(generation: String, operation: PersonalOperation): PersonalGrant? {
        val selected = custody.current()
        return try { custody.clear(generation) }
        catch (failure: Exception) {
            // A failed durable clear blocks pulls. Revoke only the exact retained
            // authorization when possible and keep local removal available to retry.
            if (selected != null && selected.generation == generation && custody.requiresRemoval()) runCatching { revoke(selected, operation) }
            throw failure
        }
    }

    private fun revoke(grant: PersonalGrant, operation: PersonalOperation) {
        status(grant.identity, operation)
        request(grant.identity, "DELETE", "/grants/${grant.grantId}", grant, null, 0, operation, 204)
    }

    private fun project(grant: PersonalGrant, operation: PersonalOperation): PersonalProject =
        PersonalProject.parse(json(authenticated(grant, "GET", "/projects/${grant.projectId}", 256 * 1024, operation).bytes), grant.projectId)

    private fun recheck(grant: PersonalGrant, expected: PersonalDescriptor, latest: Boolean, operation: PersonalOperation) {
        val current = PersonalDescriptor.parse(json(authenticated(grant, "GET", revisionPath(grant, expected.revision),
            8192, operation).bytes), grant.projectId)
        if (current != expected) throw PersonalFailure("PUBLICATION_CHANGED")
        if (latest && project(grant, operation).head != expected) throw PersonalFailure("HEAD_CHANGED")
    }

    private fun revisionPath(grant: PersonalGrant, revision: String): String {
        require(digestPattern.matches(revision))
        return "/projects/${grant.projectId}/revisions/$revision"
    }

    private fun active(generation: String, operation: PersonalOperation): PersonalGrant = custody.withGrant(generation) {
        operation.requireLive(); it
    }

    private fun authenticated(grant: PersonalGrant, method: String, path: String, limit: Int, operation: PersonalOperation): PersonalResponse {
        active(grant.generation, operation)
        status(grant.identity, operation)
        active(grant.generation, operation)
        val response = request(grant.identity, method, path, grant, null, limit, operation, 200)
        active(grant.generation, operation)
        return response
    }

    private fun status(identity: PersonalIdentity, operation: PersonalOperation) {
        val document = json(request(identity, "GET", "/status", null, null, 4096, operation, 200).bytes)
        val current = runCatching {
            fields(document, "version", "origin", "instanceId", "certificateSha256", "publicKeySha256")
            require(integer(document, "version", 1) == 1L)
            parseIdentity(document)
        }.getOrNull()
        if (current != identity) throw PersonalFailure("SERVER_IDENTITY_CHANGED")
    }

    private fun request(identity: PersonalIdentity, method: String, path: String, grant: PersonalGrant?, body: ByteArray?,
        limit: Int, operation: PersonalOperation, expected: Int): PersonalResponse {
        operation.requireLive()
        val response = try { wire.request(identity, method, API + path, grant, body, limit, operation) }
        catch (failure: PersonalFailure) { throw failure }
        catch (_: Exception) { operation.requireLive(); throw PersonalFailure("CONNECTION_UNAVAILABLE") }
        operation.requireLive()
        if (response.status != expected) throw PersonalFailure("HTTP_${response.status}")
        require(response.bytes.size <= limit)
        return response
    }
}

private fun fields(value: JSONObject, vararg names: String) = require(JsonValues.keys(value) == names.toSet())
private fun integer(value: JSONObject, name: String, maximum: Long): Long {
    val raw = value.get(name)
    require(raw is Number && raw.toString().matches(Regex("[1-9][0-9]*")))
    return checkNotNull(raw.toString().toLongOrNull()).also { require(it in 1..maximum) }
}
private fun optionalString(value: JSONObject, name: String): String? = if (value.isNull(name)) null else value.sourceString(name)
private fun parseIdentity(value: JSONObject): PersonalIdentity = PersonalIdentity(
    personalOrigin(value.sourceString("origin")), value.sourceString("instanceId"),
    optionalString(value, "certificateSha256"), optionalString(value, "publicKeySha256"),
)
private fun parseObject(text: String): JSONObject {
    val tokenizer = JSONTokener(text)
    val value = tokenizer.nextValue() as? JSONObject ?: error("Expected JSON object")
    require(tokenizer.nextClean() == '\u0000')
    return value
}
private fun json(bytes: ByteArray): JSONObject = parseObject(Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString())
private fun secureHexId(): String = ByteArray(16).also { SecureRandom().nextBytes(it) }.joinToString("") { "%02x".format(it) }
private fun reviewContext(grant: PersonalGrant, descriptor: PersonalDescriptor, latest: Boolean): String = MorayPortable.sha(
    (listOf("personal-review-v2", grant.identity.origin, grant.identity.instanceId,
        grant.identity.certificateSha256.orEmpty(), grant.identity.publicKeySha256.orEmpty(), grant.projectId,
        grant.grantId, grant.deviceId, grant.generation, MorayPortable.sha(grant.token.toByteArray(Charsets.US_ASCII)), latest.toString()) + descriptor.contextFields)
        .joinToString("\n").toByteArray(Charsets.UTF_8),
)
