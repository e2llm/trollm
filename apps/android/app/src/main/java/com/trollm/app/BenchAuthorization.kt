package com.trollm.app

import java.net.URI
import java.net.URLDecoder
import java.net.URLEncoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Base64
import org.json.JSONArray
import org.json.JSONObject

internal const val BENCH_HOST = "camp.trollm.im"
internal const val BENCH_COMPARE_URL = "https://$BENCH_HOST/measurements/"
internal const val BENCH_INVITE_URL = "${BENCH_COMPARE_URL}#bench-invitation"
internal const val BENCH_MANAGE_URL = "${BENCH_COMPARE_URL}#measure-submission-list"
internal const val BENCH_REDIRECT = "https://$BENCH_HOST/auth/android"
internal const val BENCH_ISSUER = "https://auth.trollm.im/realms/trollm"
internal const val BENCH_CLIENT = "trollm-android"
private const val PROVIDER = "$BENCH_ISSUER/protocol/openid-connect"
private const val API = "https://$BENCH_HOST/api/android/v1"
private const val ACCESS_AUDIENCE = "trollm-camp-owner"
private const val MAX_AUTH_SECONDS = 600L
private const val MAX_ACCESS_SECONDS = 300L
private val random = SecureRandom()
private val base64Url = Base64.getUrlEncoder().withoutPadding()
private val noncePattern = Regex("[A-Za-z0-9_-]{43}")
private val subjectPattern = Regex("[A-Za-z0-9_.-]{1,255}")
private val tokenPart = Regex("[a-zA-Z0-9_-]+")
private val addressPattern = Regex("[!-~]+")
private fun freshNonce(): String = base64Url.encodeToString(ByteArray(32).also(random::nextBytes))
private fun form(vararg entries: Pair<String, String>) = entries.joinToString("&") { (key, value) ->
    "$key=" + URLEncoder.encode(value, "UTF-8").replace("+", "%20")
}

internal fun benchDigest(bytes: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

internal enum class BenchEndpoint(val url: String) {
    TOKEN("$PROVIDER/token"), ACCESS("$API/access"), SEND("$API/campaigns"), RECEIPT("$API/receipt")
}

internal enum class BenchIssue {
    AUTH, NO_LINK, NO_BROWSER, STORAGE, CHANGED, NETWORK, WRONG_ACCOUNT, REJECTED, UNCONFIRMED, MISSING,
}

internal class BenchFailure(val issue: BenchIssue) : Exception()

/** Browser authorization follows RFC 8252 and RFC 9700. A transaction
 * selects a revision locally. Only independent random values
 * and protocol constants go to the external browser. No refresh credential
 * or app secret is needed. Do not log or stringify an authorization request. */
internal class BenchAuthorization private constructor(
    val state: String,
    private val nonce: String,
    private val verifier: String,
    private val started: Long,
) {
    init {
        require(listOf(state, nonce, verifier).all { it.matches(noncePattern) })
        require(started > 0)
    }

    fun url(): String {
        val challenge = base64Url.encodeToString(MessageDigest.getInstance("SHA-256").digest(verifier.toByteArray()))
        return "$PROVIDER/auth?" + form(
            "response_type" to "code", "response_mode" to "query", "client_id" to BENCH_CLIENT,
            "redirect_uri" to BENCH_REDIRECT, "scope" to "openid email", "kc_idp_hint" to "otp",
            "prompt" to "login", "max_age" to "0", "state" to state, "nonce" to nonce,
            "code_challenge" to challenge, "code_challenge_method" to "S256",
        )
    }

    fun json(): JSONObject = JSONObject().put("state", state).put("nonce", nonce).put("verifier", verifier)
        .put("started", started).put("issuer", BENCH_ISSUER).put("client", BENCH_CLIENT).put("redirect", BENCH_REDIRECT)

    fun live(now: Long): Boolean = now >= started && now - started < MAX_AUTH_SECONDS

    /** Null is a matching denial. Invalid or unsolicited links cannot consume
     * a different outstanding transaction, even from an explicit Intent. */
    fun code(link: String, now: Long): String? {
        require(live(now) && link.length <= 8192)
        val uri = URI(link)
        require(uri.rawFragment == null && link.substringBefore('?') == BENCH_REDIRECT)
        val fields = mutableMapOf<String, String>()
        for (entry in requireNotNull(uri.rawQuery).split('&')) {
            val name = entry.substringBefore('=')
            require('=' in entry && name in setOf("state", "iss", "code", "session_state", "error", "error_description", "error_uri"))
            require(fields.put(name, URLDecoder.decode(entry.substringAfter('='), "UTF-8")) == null)
        }
        require(fields["state"] == state && fields["iss"] == BENCH_ISSUER)
        if (fields.containsKey("error")) {
            require(!fields.containsKey("code"))
            return null
        }
        require("error_description" !in fields && "error_uri" !in fields)
        return requireNotNull(fields["code"]).also { require(it.matches(Regex("[A-Za-z0-9._~-]{1,2048}"))) }
    }

    fun tokenRequest(code: String) = form(
        "grant_type" to "authorization_code", "client_id" to BENCH_CLIENT, "redirect_uri" to BENCH_REDIRECT,
        "code" to code, "code_verifier" to verifier,
    ).toByteArray()

    /** These tokens are accepted only from the pinned issuer's direct HTTPS
     * token response (OIDC Core 3.1.3.7). Camp verifies the bearer signature,
     * client, authentication and rights and returns the matching subject.
     * The app never authorizes an operation on locally decoded claims alone. */
    fun token(response: JSONObject, now: Long): BenchToken {
        require(live(now) && response.sourceString("token_type").equals("Bearer", ignoreCase = true))
        val raw = response.sourceString("access_token")
        val access = claims(raw, ACCESS_AUDIENCE, now)
        require(access.sourceString("typ") == "Bearer" && access.sourceString("azp") == BENCH_CLIENT)
        val id = claims(response.sourceString("id_token"), BENCH_CLIENT, now)
        require(id.sourceString("nonce") == nonce && id.sourceString("sub") == access.sourceString("sub"))
        require(id.benchInteger("auth_time") in (started - 60)..(now + 60))
        if (id.has("at_hash")) {
            val hash = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray()).copyOf(16)
            require(id.sourceString("at_hash") == base64Url.encodeToString(hash))
        }
        return BenchToken(raw, access.sourceString("sub"), access.benchInteger("exp"))
    }

    private fun claims(raw: String, audience: String, now: Long): JSONObject {
        val parts = raw.split('.')
        require(parts.size == 3 && parts.all { it.matches(tokenPart) })
        fun decode(index: Int) = JSONObject(Base64.getUrlDecoder().decode(parts[index]).decodeToString(throwOnInvalidSequence = true))
        require(decode(0).sourceString("alg") == "RS256")
        val claims = decode(1)
        require(claims.sourceString("iss") == BENCH_ISSUER)
        require(claims.sourceString("sub").matches(subjectPattern))
        require(!claims.has("azp") || claims.sourceString("azp") == BENCH_CLIENT)
        val aud = claims.get("aud")
        require(aud == audience || aud is JSONArray && aud.length() == 1 && aud.sourceString(0) == audience)
        val issued = claims.benchInteger("iat")
        val expires = claims.benchInteger("exp")
        require(issued in (started - 60)..(now + 60) && expires > now && expires - issued in 1..MAX_ACCESS_SECONDS)
        if (claims.has("nbf")) require(claims.benchInteger("nbf") <= now)
        return claims
    }

    companion object {
        fun start(now: Long) = BenchAuthorization(freshNonce(), freshNonce(), freshNonce(), now)

        fun parse(json: JSONObject): BenchAuthorization {
            require(json.sourceString("issuer") == BENCH_ISSUER && json.sourceString("client") == BENCH_CLIENT &&
                json.sourceString("redirect") == BENCH_REDIRECT)
            return BenchAuthorization(json.sourceString("state"), json.sourceString("nonce"), json.sourceString("verifier"), json.benchInteger("started"))
        }
    }
}

internal fun JSONObject.benchInteger(name: String): Long = when (val value = get(name)) {
    is Int -> value.toLong()
    is Long -> value
    else -> throw IllegalArgumentException()
}

/** Process memory only. No credentials in saved instance state, Intents or measurements. */
internal class BenchToken(val value: String, val subject: String, private val expires: Long) {
    fun live(now: Long) = secondsLeft(now) > 0
    fun secondsLeft(now: Long) = (expires - now).takeIf { it in 1..MAX_ACCESS_SECONDS + 60 } ?: 0L
    val owner = benchDigest("$BENCH_ISSUER\u0000$subject".toByteArray())
}

internal enum class BenchRight { GRANTED, NEEDED, PENDING, EXPIRED, PAUSED }

internal class BenchAccount(val token: BenchToken, json: JSONObject) {
    val email = json.sourceString("email")
    val right: BenchRight

    init {
        require(json.sourceString("subject") == token.subject && email.length in 3..254 &&
            email.matches(addressPattern) && email.count { it == '@' } == 1 && email.first() != '@' && email.last() != '@')
        val status = json.sourceString("status")
        val invited = json.get("invited") as Boolean
        val paused = json.get("paused") as Boolean
        require(status in setOf("none", "pending", "approved", "expired", "revoked", "cancelled"))
        right = when {
            invited && status == "approved" -> BenchRight.GRANTED
            paused -> BenchRight.PAUSED
            status == "pending" -> BenchRight.PENDING
            status == "expired" || status == "revoked" -> BenchRight.EXPIRED
            else -> BenchRight.NEEDED
        }
    }
}
