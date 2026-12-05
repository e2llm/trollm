package com.trollm.app

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class ModelSetupTest {
    private val valid = ModelRequirement("Coder", "https://example.com/model.gguf", "a".repeat(64), 100, 4096)

    private fun rejects(model: ModelRequirement) {
        try { model.validate(); fail("Expected invalid model to be rejected") }
        catch (_: IllegalArgumentException) { }
    }

    @Test fun acceptsPinnedModelWithExplicitSampling() {
        valid.validate()
        valid.copy(temperature = 0.0, topP = 1.0).validate()
        requireSafeSetupKey("coder-2_custom")
    }

    @Test fun anonymousConnectionNeedsOnlyItsEndpoint() {
        val connection = JSONObject().put("url", "https://docs.example/mcp").put("auth", "anonymous")
        val setup = JSONObject().put("format", "trollm.flow-setup.v1").put("title", "Public read")
            .put("models", JSONObject()).put("connections", JSONObject().put("docs", connection))
        for (explicitNull in listOf(false, true)) {
            if (explicitNull) connection.put("issuerUrl", JSONObject.NULL)
            val parsed = FlowSetup.parse(setup.toString()).connections.getValue("docs")
            assertTrue(parsed.isAnonymous)
            assertEquals("https://docs.example/mcp", parsed.url)
            assertNull(parsed.issuerUrl)
        }
        for (issuer in listOf("", "https://identity.example")) {
            connection.put("issuerUrl", issuer)
            assertTrue(runCatching { FlowSetup.parse(setup.toString()) }.isFailure)
        }
    }

    @Test fun rejectsMissingIdentityInvalidSamplingAndUnsafeUrls() {
        rejects(valid.copy(sha256 = "A".repeat(64)))
        rejects(valid.copy(sizeBytes = 0))
        rejects(valid.copy(ctx = 0))
        rejects(valid.copy(temperature = Double.NaN))
        rejects(valid.copy(temperature = 2.01))
        rejects(valid.copy(topP = 0.0))
        rejects(valid.copy(topP = Double.POSITIVE_INFINITY))
        rejects(valid.copy(url = "http://example.com/model"))
        rejects(valid.copy(url = "https://user:password@example.com/model"))
        rejects(valid.copy(label = " "))
    }

    @Test fun requiresAnExactPinForOfflineModels() {
        val offline = valid.copy(url = "urn:sha256:${valid.sha256}")
        offline.validate()
        assertTrue(offline.requiresLocalFile)
        assertFalse(valid.requiresLocalFile)
        rejects(offline.copy(sha256 = "b".repeat(64)))
        rejects(offline.copy(url = "${offline.url}/model.gguf"))
    }

    @Test fun rejectsSlotsThatCouldEscapeLegacyModelDirectory() {
        for (slot in listOf("../coder", "/coder", "coder.gguf", "", "a/b", "a\\b")) {
            try { requireSafeSetupKey(slot); fail("Expected unsafe slot to be rejected") }
            catch (_: IllegalArgumentException) { }
        }
    }

    @Test fun bitnetEngineRoundTripsAndLegacyDefaultIsUnchanged() {
        val json = """{"format":"trollm.flow-setup.v1","title":"Reason","models":{"coder":{"label":"Candidate","url":"https://example.com/model.gguf","sha256":"${BITNET_SHA256}","sizeBytes":${BITNET_BYTES},"ctx":2048,"engine":"bitnet"}}}"""
        val setup = FlowSetup.parse(json)
        assertEquals(ModelEngine.BITNET, setup.models.getValue("coder").engine)
        val configured = org.json.JSONObject(setup.configuration(mapOf("coder" to "/models/pinned.gguf")))
        assertEquals("bitnet", configured.getJSONObject("models").getJSONObject("coder").getString("engine"))

        assertTrue(setup.unavailableModelEngineReason(false) != null)
        assertNull(setup.unavailableModelEngineReason(true))
        var inspected = false
        try {
            setup.inspectModelStorage(false) { inspected = true }
            fail("Expected unsupported storage inspection to be rejected")
        } catch (_: ModelPreparationException) { }
        assertFalse(inspected)
        setup.inspectModelStorage(true) { inspected = true }
        assertTrue(inspected)
        assertFalse(canVerifyModelFile(BITNET_SHA256, false))
        assertTrue(canVerifyModelFile(BITNET_SHA256, true))
        assertTrue(canVerifyModelFile(valid.sha256, false))
        assertTrue(transferBlocksNewDownload(BITNET_SHA256, false) { true })
        assertFalse(transferBlocksNewDownload(BITNET_SHA256, false) { false })
        assertTrue(transferBlocksNewDownload(valid.sha256, false) { error("ordinary owned record must be reconciled") })
        assertTrue(ModelEngine.BITNET.unavailableReason(false) != null)
        assertNull(ModelEngine.BITNET.unavailableReason(true))
        val legacy = FlowSetup.parse(json.replace(BITNET_SHA256, "a".repeat(64)).replace("\"engine\":\"bitnet\"", "\"engine\":\"llamaCpp\""))
        assertEquals(ModelEngine.LLAMA_CPP, legacy.models.getValue("coder").engine)
        val legacyJson = org.json.JSONObject(legacy.configuration(mapOf("coder" to "/models/pinned.gguf")))
        assertFalse(legacyJson.getJSONObject("models").getJSONObject("coder").has("engine"))

        try { FlowSetup.parse(json.replace("bitnet", "unknown")); fail("Expected unknown engine to be rejected") }
        catch (_: IllegalArgumentException) { }
    }
}
