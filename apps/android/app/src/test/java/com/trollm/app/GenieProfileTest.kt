package com.trollm.app

import java.security.MessageDigest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertTrue
import org.junit.Test

class GenieProfileTest {
    @Test fun validatesDeviceAndBindsEveryMeasurementToTheOriginal() {
        val phone = GenieDevice("Example", "Example phone", "Example SoC", "Example firmware", 35)
        val version = JSONObject().put("major", 1).put("minor", 0).put("patch", 0)
        val metrics = JSONObject()
        listOf("num-prompt-tokens", "prompt-processing-rate", "time-to-first-token",
            "num-generated-tokens", "token-generation-rate", "token-generation-time").forEach {
            metrics.put(it, JSONObject().put("value", 3).put("unit", "fixture-unit"))
        }
        val query = JSONObject(metrics.toString()).put("type", "GenieDialog_query").put("duration", 3).put("start", 1).put("stop", 4)
        val raw = JSONObject()
            .put("header", JSONObject().put("header_version", version).put("version", version).put("artifact_type", "test"))
            .put("metadata", JSONObject().put("timestamp", 1))
            .put("components", JSONArray().put(JSONObject().put("name", "test").put("type", "dialog")
                .put("events", JSONArray().put(query)))).toString().toByteArray()
        val sha = MessageDigest.getInstance("SHA-256").digest(raw).joinToString("") { "%02x".format(it) }
        val pins = JSONObject().put("profile", sha)
        listOf("config", "prompt", "compiledModel", "runner", "genieLibrary", "htpLibrary").forEach { pins.put(it, "a".repeat(64)) }
        val document = JSONObject().put("format", "trollm.genie-device-profile.v1")
            .put("source", "operator-attested-physical-device")
            .put("computeEvidence", "profile-and-config-bound; hardware residency requires independent backend evidence")
            .put("contextTokens", 2048)
            .put("provenance", JSONObject().put("format", "trollm.genie-profile-provenance.v1")
                .put("runtime", JSONObject().put("qairtVersion", "2.42.0.251225").put("backend", "QnnHtp"))
                .put("device", JSONObject().put("manufacturer", phone.manufacturer).put("model", phone.model)
                    .put("soc", phone.soc).put("firmware", phone.firmware).put("androidSdk", phone.sdk).put("abi", "arm64-v8a"))
                .put("model", JSONObject().put("name", "fixture").put("revision", "1").put("precision", "fixture"))
                .put("run", JSONObject().put("loadState", "cold").put("captureTimestampUtc", "2026-11-23T12:00:00Z"))
                .put("sha256", pins))
            .put("observed", JSONObject().put("headerVersion", "1.0.0").put("profileVersion", "1.0.0")
                .put("artifactType", "test").put("nativeTimestamp", 1).put("boundary", "GenieDialog_query").put("metrics", metrics))

        val selected = GenieProfile(document.toString().toByteArray(), phone)
        selected.verifyOriginal(raw)
        assertTrue(runCatching { selected.verifyOriginal(raw + byteArrayOf(32)) }.isFailure)
        assertTrue(runCatching { GenieProfile(document.toString().toByteArray(), phone.copy(soc = "Other")) }.isFailure)
        metrics.getJSONObject("time-to-first-token").put("value", 4)
        val changed = GenieProfile(document.toString().toByteArray(), phone)
        assertTrue(runCatching { changed.verifyOriginal(raw) }.isFailure)
    }
}
