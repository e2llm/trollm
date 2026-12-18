package com.trollm.app

import android.content.Context
import android.content.Intent
import android.os.Build
import java.io.File
import java.net.URI
import java.security.MessageDigest
import java.util.Timer
import java.util.TimerTask
import org.json.JSONObject
import javax.net.ssl.HttpsURLConnection
import uniffi.trollm_uniffi.DiagnosticBuildIdentity
import uniffi.trollm_uniffi.DiagnosticDevice
import uniffi.trollm_uniffi.TrollmRuntime

internal object DeviceDiagnostics {
    private const val RECEIVER = "evidence-receiver"
    private const val MAX_UPLOAD = 16 * 1024 * 1024
    private val bearerSyntax = Regex("[A-Za-z0-9._~+/-]+={0,4}")

    @Volatile private var device: DiagnosticDevice? = null

    fun identity(context: Context): DiagnosticDevice = device ?: synchronized(this) {
        device ?: run {
            val embedded = EmbeddedBuildIdentity.read(context)
            DiagnosticDevice(
                manufacturer = Build.MANUFACTURER,
                model = Build.MODEL,
                socManufacturer = Build.SOC_MANUFACTURER,
                socModel = Build.SOC_MODEL,
                androidSdk = Build.VERSION.SDK_INT.toUInt(),
                firmwareBuild = Build.FINGERPRINT,
                abi = Build.SUPPORTED_64_BIT_ABIS.firstOrNull().orEmpty(),
                applicationId = context.packageName,
                apkSha256 = File(context.applicationInfo.sourceDir).inputStream().buffered().use { input ->
                    val digest = MessageDigest.getInstance("SHA-256")
                    val block = ByteArray(64 * 1024)
                    while (true) {
                        val size = input.read(block)
                        if (size == -1) break
                        digest.update(block, 0, size)
                    }
                    digest.digest().hex()
                },
                revision = BuildConfig.SOURCE_REVISION,
                buildIdentity = DiagnosticBuildIdentity(
                    appVersion = BuildConfig.VERSION_NAME,
                    appVersionCode = BuildConfig.VERSION_CODE.toUInt(),
                    editorRevision = embedded?.editorRevision,
                    perfettoRevision = embedded?.perfettoRevision,
                ),
            ).also { device = it }
        }
    }

    fun sample(context: Context, runtime: TrollmRuntime, runId: String) {
        val timeline = runtime.hardwareTimelineSamplingWorker(runId)
        val checkpoint = runtime.diagnosticSamplingWorker(runId)
        if (timeline == null && checkpoint == null) return
        val poll = AndroidHardwareObservations.capture(context)
        timeline?.let { runtime.recordHardwareTimelinePoll(runId, it, poll.startedNs, poll.readings) }
        checkpoint?.let { runtime.recordDiagnosticHardwareSample(runId, it, poll.sample) }
    }

    fun shareIntent(context: Context, bytes: ByteArray, title: String = "Share diagnostic export"): Intent =
        TimedDiagnosticShares.shareIntent(context, bytes, title)

    private fun prefs(context: Context) = context.getSharedPreferences("diagnostic-receiver", Context.MODE_PRIVATE)
    fun receiver(context: Context): String = prefs(context).getString("url", "").orEmpty()

    fun saveReceiver(context: Context, target: String, token: String) {
        val endpoint = receiverEndpoint(target)
        require(token.length <= 512 && bearerSyntax.matches(token))
        SecretsStore(context, diagnostic = true).setToken(RECEIVER, endpoint, token)
        check(prefs(context).edit().putString("url", endpoint).commit())
    }

    fun clearReceiver(context: Context) {
        SecretsStore(context, diagnostic = true).removeToken(RECEIVER)
        check(prefs(context).edit().remove("url").commit())
    }

    fun upload(context: Context, target: String, bytes: ByteArray): Boolean {
        check(bytes.size <= MAX_UPLOAD)
        val digest = sha256(bytes)
        val (status, reply) = receiverRequest(context, target, "/v1/evidence/$digest", "PUT", bytes, setOf(200, 201))
        check(reply.optString("sha256") == digest && reply.optString("status") == "stored")
        return status == 201
    }

    fun queueDelivery(context: Context, target: String, evidenceSha: String, delivery: String, includeContent: Boolean): Boolean {
        require(Regex("[a-f0-9]{64}").matches(evidenceSha))
        require(delivery == "mlflow" || (delivery == "evalhub" && !includeContent))
        val body = "{\"includeReviewedContent\":$includeContent}".toByteArray(Charsets.UTF_8)
        val (status, reply) = receiverRequest(context, target, "/v1/evidence/$evidenceSha/deliveries/$delivery",
            "POST", body, setOf(200, 202))
        check(reply.optString("sha256") == evidenceSha && reply.optString("status") == "accepted" &&
            reply.optString("target") == delivery)
        return status == 202
    }

    private fun receiverRequest(
        context: Context, target: String, path: String, method: String, bytes: ByteArray,
        expectedStatuses: Set<Int>,
    ): Pair<Int, JSONObject> {
        val endpoint = receiverEndpoint(target)
        check(receiver(context) == endpoint)
        val token = checkNotNull(SecretsStore(context, diagnostic = true).token(RECEIVER, endpoint))
        val connection = URI.create(endpoint + path).toURL().openConnection() as HttpsURLConnection
        val deadline = Timer("trollm-receiver-deadline", true)
        deadline.schedule(object : TimerTask() {
            override fun run() { runCatching { connection.disconnect() } }
        }, 30_000)
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 10_000
            connection.readTimeout = 15_000
            connection.requestMethod = method
            connection.setRequestProperty("Content-Type", "application/json")
            connection.setRequestProperty("Authorization", "Bearer $token")
            connection.doOutput = true
            connection.setFixedLengthStreamingMode(bytes.size)
            connection.outputStream.use { it.write(bytes) }
            val status = connection.responseCode
            check(status in expectedStatuses)
            val reply = connection.inputStream.use { it.readNBytes(4097) }
            check(reply.size <= 4096)
            return status to JSONObject(reply.toString(Charsets.UTF_8))
        } finally {
            deadline.cancel()
            connection.disconnect()
        }
    }

    fun sha256(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(bytes).hex()

    private fun ByteArray.hex() = joinToString("") { "%02x".format(it) }
}
