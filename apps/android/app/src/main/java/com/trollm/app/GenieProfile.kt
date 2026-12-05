package com.trollm.app

import android.os.Build
import java.io.InputStream
import java.nio.ByteBuffer
import java.security.MessageDigest
import org.json.JSONObject

internal data class GenieDevice(val manufacturer: String, val model: String, val soc: String, val firmware: String, val sdk: Int) {
    companion object {
        fun current() = GenieDevice(Build.MANUFACTURER, Build.MODEL, Build.SOC_MODEL, Build.FINGERPRINT, Build.VERSION.SDK_INT)
    }
}

internal class GenieProfile(val bytes: ByteArray, val device: GenieDevice) {
    val document = json(bytes)
    val provenance = document.getJSONObject("provenance")
    val runtime = provenance.getJSONObject("runtime")
    val model = provenance.getJSONObject("model")
    val observed = document.getJSONObject("observed")
    val metrics = observed.getJSONObject("metrics")
    val digests = provenance.getJSONObject("sha256")
    val profileSha: String = digests.getString("profile")

    init {
        document.fields("format", "source", "computeEvidence", "contextTokens", "provenance", "observed")
        require(document["format"] == "trollm.genie-device-profile.v1" &&
            document["source"] == "operator-attested-physical-device" &&
            document["computeEvidence"] == "profile-and-config-bound; hardware residency requires independent backend evidence")
        require(document.unsigned("contextTokens") in 1..4294967295L)
        provenance.fields("format", "runtime", "device", "model", "run", "sha256")
        require(provenance["format"] == "trollm.genie-profile-provenance.v1")
        runtime.fields("qairtVersion", "backend")
        require(runtime["backend"] == "QnnHtp" && version.matches(runtime.label("qairtVersion")))
        model.fields("name", "revision", "precision")
        model.keys().forEach { model.label(it) }
        digests.fields("profile", "config", "prompt", "compiledModel", "runner", "genieLibrary", "htpLibrary")
        digests.keys().forEach { require(digest.matches(digests.label(it))) }
        val pinnedDevice = provenance.getJSONObject("device")
        pinnedDevice.fields("manufacturer", "model", "soc", "firmware", "androidSdk", "abi")
        require(pinnedDevice["abi"] == "arm64-v8a" && pinnedDevice.unsigned("androidSdk") == device.sdk.toLong() &&
            pinnedDevice.label("manufacturer") == device.manufacturer && pinnedDevice.label("model") == device.model &&
            pinnedDevice.label("soc") == device.soc && pinnedDevice.label("firmware") == device.firmware) {
            "The profile identifies a different phone configuration or Android build."
        }
        val run = provenance.getJSONObject("run")
        val base = setOf("loadState", "captureTimestampUtc")
        val case = setOf("casePackSha256", "caseId", "repeat")
        require(run.keys().asSequence().toSet() in setOf(base, base + case))
        require(run.optString("loadState") in setOf("cold", "warm", "unknown"))
        require(run.label("captureTimestampUtc").matches(Regex("[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z")))
        if (run.has("caseId")) {
            require(digest.matches(run.label("casePackSha256")) && caseId.matches(run.label("caseId")))
            require(run.unsigned("repeat") in 1..4294967295L)
        }
        observed.fields("headerVersion", "profileVersion", "artifactType", "nativeTimestamp", "boundary", "metrics")
        require(observed["boundary"] == "GenieDialog_query" &&
            version.matches(observed.label("headerVersion")) && version.matches(observed.label("profileVersion")))
        observed.label("artifactType")
        observed.unsigned("nativeTimestamp")
        metrics.fields(*fields)
        fields.forEach { name ->
            val metric = metrics.getJSONObject(name)
            metric.fields("value", "unit")
            require(metric.label("unit").length <= 128)
            val count = metric.number("value")
            if (name.startsWith("num-")) require(count in 1.0..4294967295.0 && count % 1.0 == 0.0)
        }
    }

    fun verifyOriginal(raw: ByteArray) {
        val sha = MessageDigest.getInstance("SHA-256").digest(raw).joinToString("") { "%02x".format(it) }
        require(sha == profileSha) { "The Genie file does not match the recorded SHA-256." }
        val original = json(raw)
        val header = original.getJSONObject("header")
        require(header["artifact_type"] == observed["artifactType"])
        require(triplet(header.getJSONObject("header_version")) == observed["headerVersion"])
        require(triplet(header.getJSONObject("version")) == observed["profileVersion"])
        require(original.getJSONObject("metadata")["timestamp"] == observed["nativeTimestamp"])
        val components = original.getJSONArray("components")
        require(components.length() == 1)
        val dialog = components.getJSONObject(0)
        require(dialog["type"] == "dialog")
        val events = dialog.getJSONArray("events")
        require(events.length() in 1..3)
        val lifecycle = (0 until events.length()).map(events::getJSONObject)
        val eventTypes = lifecycle.map { it.getString("type") }
        require(eventTypes.toSet().size == eventTypes.size &&
            eventTypes.all { it in setOf("GenieDialog_create", "GenieDialog_query", "GenieDialog_free") })
        var previousStop = 0L
        lifecycle.forEach { event ->
            event.unsigned("duration")
            val start = event.unsigned("start")
            val stop = event.unsigned("stop")
            require(previousStop <= start && start <= stop)
            previousStop = stop
        }
        val query = lifecycle.single { it["type"] == "GenieDialog_query" }
        fields.forEach { name ->
            val actual = query.getJSONObject(name)
            val expected = metrics.getJSONObject(name)
            require(actual["unit"] == expected["unit"] && actual.number("value") == expected.number("value"))
        }
    }

    companion object {
        const val MAX_BYTES = 2 * 1024 * 1024
        private val digest = Regex("[a-f0-9]{64}")
        private val caseId = Regex("[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
        private val version = Regex("[0-9]+\\.[0-9]+\\.[0-9]+(?:\\.[A-Za-z0-9]+){0,2}")
        private val fields = arrayOf(
            "num-prompt-tokens", "prompt-processing-rate", "time-to-first-token", "num-generated-tokens",
            "token-generation-rate", "token-generation-time",
        )

        private fun triplet(value: JSONObject): String = listOf("major", "minor", "patch").joinToString(".") {
            val number = value[it] as? Number
            require(number is Int || number is Long)
            number.toLong().also { part -> require(part in 0..4294967295L) }.toString()
        }

        private fun json(bytes: ByteArray): JSONObject {
            require(bytes.isNotEmpty() && bytes.size <= MAX_BYTES)
            return JSONObject(Charsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString())
        }

        fun read(input: InputStream): ByteArray {
            val bytes = input.readNBytes(MAX_BYTES + 1)
            require(bytes.size <= MAX_BYTES)
            return bytes
        }
    }
}

private fun JSONObject.fields(vararg names: String) =
    require(keys().asSequence().toSet() == names.toSet())

private fun JSONObject.label(key: String): String {
    val value = get(key) as? String ?: error("Invalid profile field.")
    require(value.isNotBlank() && value.length <= 256 && value.none { it.isISOControl() })
    return value
}

private fun JSONObject.number(key: String): Double {
    val value = (get(key) as? Number)?.toDouble() ?: error("Invalid profile metric.")
    require(value.isFinite() && value >= 0)
    return value
}


private fun JSONObject.unsigned(key: String): Long {
    val value = get(key)
    require(value is Int || value is Long)
    return (value as Number).toLong().also { require(it >= 0) }
}
