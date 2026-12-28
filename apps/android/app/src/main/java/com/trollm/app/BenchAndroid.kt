package com.trollm.app

import android.content.Context
import android.content.Intent
import android.content.pm.verify.domain.DomainVerificationManager
import android.content.pm.verify.domain.DomainVerificationUserState
import android.net.Uri
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.nio.file.Files
import java.net.CookieHandler
import java.net.URL
import java.util.UUID
import java.util.concurrent.ScheduledThreadPoolExecutor
import java.util.concurrent.TimeUnit
import javax.net.ssl.HttpsURLConnection
import net.openid.appauth.browser.AnyBrowserMatcher
import net.openid.appauth.browser.BrowserSelector
import org.json.JSONObject

/** A user-selected association alone does not verify a signing certificate. */
internal fun verifiedBenchReturn(
    packageName: String,
    release: Boolean,
    linksAllowed: Boolean,
    hostState: Int?,
): Boolean = release && packageName == "com.trollm.app" && linksAllowed &&
    hostState == DomainVerificationUserState.DOMAIN_STATE_VERIFIED

internal fun hasBenchReturn(context: Context): Boolean = runCatching {
    val state = context.getSystemService(DomainVerificationManager::class.java)
        ?.getDomainVerificationUserState(context.packageName)
    verifiedBenchReturn(context.packageName, !BuildConfig.DEBUG && !BuildConfig.DIAGNOSTIC,
        state?.isLinkHandlingAllowed == true, state?.hostToStateMap?.get(BENCH_HOST))
}.getOrDefault(false)

internal fun openBenchBrowser(context: Context, url: String) {
    try {
        // Select a full external browser. An app registered only for a
        // particular HTTPS path must not receive the authorization request.
        val browser = checkNotNull(BrowserSelector.select(context, AnyBrowserMatcher.INSTANCE))
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))
            .addCategory(Intent.CATEGORY_BROWSABLE).setPackage(browser.packageName))
    } catch (_: Exception) {
        throw BenchFailure(BenchIssue.NO_BROWSER)
    }
}

/** A login may outlive the activity or process. Closing one must still
 * work if the next encrypted preferences rewrite runs out of space.
 * Revoke the old visit before touching preferences. The private file
 * contains only a random generation, never a verifier or a campaign.
 * Transfer receipts do not depend on it. Access is serialized by the controller.
 */
internal class BenchVisitCustody(
    private val marker: File,
    private val encrypted: BenchCustody,
) : BenchCustody by encrypted {
    private var discard = false

    override fun read(key: String): JSONObject? {
        if (key != "visit") return encrypted.read(key)
        if (!discard) {
            val record = encrypted.read(key) ?: return null
            val generation = record.optString("generation")
            if (generation.length == 36 && marker.length() == 36L && marker.readText() == generation) {
                return record.getJSONObject("visit")
            }
        }
        // Even when both stores were unavailable, never accept a callback
        // in this process. Retry erasing the stale encrypted record.
        runCatching { commit(key, null) }
        return null
    }

    override fun commit(key: String, value: JSONObject?) {
        if (key != "visit") return encrypted.commit(key, value)
        discard = true
        val removed = runCatching { Files.deleteIfExists(marker.toPath()) }
        if (value == null) {
            // Still attempt to clear the record if removing the marker failed.
            encrypted.commit(key, null)
        } else {
            removed.getOrThrow()
            val generation = UUID.randomUUID().toString()
            encrypted.commit(key, JSONObject().put("generation", generation).put("visit", value))
            FileOutputStream(marker).use {
                it.write(generation.toByteArray(Charsets.US_ASCII))
                it.fd.sync()
            }
        }
        discard = false
    }
}

/** Separate from app OAuth, MCP and diagnostic custody. A failed commit may
 * have changed the in-memory preferences map. Keep the previous durable
 * value available and force each retry to write a fresh envelope. */
internal class BenchEncryptedStore(context: Context) : BenchCustody {
    private val prefs by lazy {
        EncryptedSharedPreferences.create(
            context, FILE,
            MasterKey.Builder(context).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
        )
    }
    private val uncertain = mutableMapOf<String, String?>()

    companion object {
        private const val FILE = "trollm_bench_contribution"

        // Opening the benchmark for the first time needs neither a key nor
        // a writable account store. The encrypted store uses this same file.
        fun present(context: Context) = context.getSharedPreferences(FILE, Context.MODE_PRIVATE).all.isNotEmpty()
    }

    private fun readRaw(key: String): String? =
        if (uncertain.containsKey(key)) uncertain[key] else prefs.getString(key, null)

    override fun transferIds(): Set<String> = (prefs.all.keys + uncertain.keys)
        .filter { it.startsWith("campaign.") }.map { it.removePrefix("campaign.") }.toSet()

    override fun read(key: String): JSONObject? = readRaw(key)?.let {
        JSONObject(it).get("value").takeUnless { value -> value === JSONObject.NULL } as JSONObject?
    }

    override fun commit(key: String, value: JSONObject?) {
        val prior = readRaw(key)
        val wrapped = JSONObject().put("write", UUID.randomUUID().toString()).put("value", value ?: JSONObject.NULL)
        uncertain[key] = prior
        check(prefs.edit().putString(key, wrapped.toString()).commit())
        uncertain.remove(key)
        if (value == null) prefs.edit().remove(key).apply()
    }
}

/** Only fixed HTTPS paths can receive these requests. No connection reuses
 * browser state, follows redirects or exposes a remote error body to UI. */
internal class BenchHttps(
    private val open: (URL) -> HttpsURLConnection = { it.openConnection() as HttpsURLConnection },
) : BenchWire {
    private companion object {
        val missingReceipt = """{"error":"receipt_not_found"}""".toByteArray()
        val timer by lazy {
            ScheduledThreadPoolExecutor(1) { task -> Thread(task, "bench-transfer-timeout").apply { isDaemon = true } }
                .apply { removeOnCancelPolicy = true }
        }
    }

    override fun request(endpoint: BenchEndpoint, token: BenchToken?, body: ByteArray?): BenchResponse {
        require((endpoint == BenchEndpoint.TOKEN) == (token == null))
        require((endpoint == BenchEndpoint.ACCESS) == (body == null))
        require(body == null || body.size in 1..BENCHMARK_MAX_EXPORT_BYTES)
        check(CookieHandler.getDefault() == null)
        val connection = open(URL(endpoint.url))
        val timeout = timer.schedule({ connection.disconnect() }, 45L, TimeUnit.SECONDS)
        try {
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.connectTimeout = 15_000
            connection.readTimeout = 15_000
            connection.requestMethod = if (body == null) "GET" else "POST"
            // Android's default User-Agent can include device model and
            // build details, even for a sign-in or a receipt lookup.
            connection.setRequestProperty("User-Agent", "trollm")
            connection.setRequestProperty("Cache-Control", "no-store")
            connection.setRequestProperty("Accept", "application/json")
            connection.setRequestProperty("Accept-Encoding", "identity")
            if (token != null) {
                connection.setRequestProperty("Authorization", "Bearer ${token.value}")
                if (body != null) connection.setRequestProperty("X-Camp-Subject", token.subject)
            }
            if (body != null) {
                if (endpoint == BenchEndpoint.SEND) connection.setRequestProperty("X-Camp-Body-SHA256", benchDigest(body))
                connection.setRequestProperty("Content-Type", if (endpoint == BenchEndpoint.TOKEN)
                    "application/x-www-form-urlencoded" else "application/json")
                connection.doOutput = true
                connection.setFixedLengthStreamingMode(body.size)
                connection.outputStream.use { it.write(body) }
            }
            val status = connection.responseCode
            val rejection = endpoint in listOf(BenchEndpoint.RECEIPT, BenchEndpoint.SEND) && status in 400..499
            if (status != 200 && !rejection) return BenchResponse(status)
            val limit = if (endpoint == BenchEndpoint.TOKEN) 64 * 1024 else 8 * 1024
            if (connection.contentLengthLong > limit ||
                !connection.contentType.orEmpty().substringBefore(';').trim().equals("application/json", ignoreCase = true)) {
                throw IOException()
            }
            val stream = if (rejection) connection.errorStream ?: return BenchResponse(status) else connection.inputStream
            val response = stream.use { BundleInput.read(it, limit) }
            // JSONObject accepts trailing text and some non-JSON syntax.
            // Only Camp's exact owner-scoped miss can enable another send.
            if (endpoint == BenchEndpoint.RECEIPT && status == 404 && !response.contentEquals(missingReceipt)) {
                return BenchResponse(status)
            }
            val parsed = try {
                JSONObject(response.decodeToString(throwOnInvalidSequence = true))
            } catch (_: Exception) {
                throw IOException()
            }
            // A malformed rejection cannot clear a pending upload either.
            if (rejection && !response.contentEquals(parsed.toString().toByteArray())) return BenchResponse(status)
            return BenchResponse(status, parsed)
        } finally {
            timeout.cancel(false)
            connection.disconnect()
        }
    }
}
