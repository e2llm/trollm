package com.trollm.app

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class FlowSetupOverridesTest {
    private val flow = "a".repeat(64)
    private val otherFlow = "b".repeat(64)
    private val defaults = FlowSetup("Pinned title", "Pinned description", "Input", "Enter text",
        mapOf("coder" to ModelRequirement("Pinned coder", "https://example.com/default.gguf", "c".repeat(64), 100, 4096)),
        mapOf("browser" to ConnectionRequirement("https://example.com/mcp", "oauth", "https://example.com/issuer")))

    private fun fails(block: () -> Unit) {
        try { block(); fail("Expected invalid settings to fail") } catch (_: Exception) { }
    }

    @Test fun anonymousEndpointKeepsItsDeclaredDestinationAlongsideAnEditableConnection() {
        val publicConnection = ConnectionRequirement("https://docs.example/mcp", "anonymous", null)
        val mixed = defaults.copy(connections = defaults.connections + ("docs" to publicConnection))
        assertEquals(setOf("browser"), mixed.signInConnections.keys)
        assertEquals(setOf("browser"), mixed.requiredSignInConnections(true).keys)
        assertTrue(mixed.requiredSignInConnections(false).isEmpty())
        assertEquals(setOf("browser", "docs"), mixed.connections.keys)
        val equivalent = FlowSetupOverrides(connections = mapOf(
            "docs" to "https://DOCS.EXAMPLE:443/mcp",
            "browser" to "https://other.example/mcp",
        )).applyTo(mixed)
        assertEquals(publicConnection, equivalent.connections.getValue("docs"))
        assertEquals("https://other.example/mcp", equivalent.connections.getValue("browser").url)
        for (url in listOf("https://other.example/mcp", "https://docs.example/other", "https://docs.example/mcp?copy=1")) {
            val changed = FlowSetupOverrides(connections = mapOf("docs" to url))
            fails { FlowSetupOverrides.parse(changed.toJson(), mixed) }
            fails { changed.applyTo(mixed) }
        }
    }

    @Test fun persistenceRoundtripIsPerPinnedFlowAndPreservesDescriptorMetadata() {
        val saved = mutableMapOf<String, String>()
        fun store() = FlowSetupOverrideStore({ saved[it] }, { key, value ->
            if (value == null) saved.remove(key) else saved[key] = value
            true
        })
        val customized = defaults.copy(
            models = mapOf("coder" to defaults.models.getValue("coder").copy(url = "https://other.example/model.gguf",
                sha256 = "d".repeat(64), sizeBytes = 200, ctx = 2048, temperature = 0.7, topP = 0.8)),
            connections = mapOf("browser" to defaults.connections.getValue("browser").copy(url = "https://other.example/mcp")),
        )
        store().save(flow, defaults, customized)
        // A newly created store uses persisted bytes, not an in-memory overlay.
        assertEquals(customized, store().load(flow, defaults))
        assertEquals("coder (custom model)", store().load(flow, defaults).modelDisplayLabel("coder", defaults))
        assertEquals(defaults, store().load(otherFlow, defaults))
        val persisted = JSONObject(saved.getValue(flow))
        assertEquals(setOf("version", "models", "connections"), persisted.keys().asSequence().toSet())
        assertFalse(saved.getValue(flow).contains("Pinned title"))
        assertFalse(saved.getValue(flow).contains("issuer"))
        assertFalse(saved.getValue(flow).contains("oauth"))
        store().restore(flow)
        assertTrue(saved.isEmpty())
        assertEquals(defaults, store().load(flow, defaults))
    }

    @Test fun reviewedPersonalRevisionRetryRequiresExplicitApprovalOfSavedModelAndSamplingOverrides() {
        val personal = defaults.copy(connections = emptyMap())
        val pinned = personal.models.getValue("coder")
        val saved = mutableMapOf<String, String>()
        val store = FlowSetupOverrideStore({ saved[it] }, { key, value ->
            if (value == null) saved.remove(key) else saved[key] = value
            true
        })
        val custom = pinned.copy(
            url = "https://downloads.example:8443/private/model.gguf?token=secret",
            sha256 = "d".repeat(64), sizeBytes = 200, ctx = 2048,
            temperature = 0.7, topP = 0.8,
        )
        store.save(flow, personal, personal.copy(models = mapOf("coder" to custom)))
        val storedBytes = saved.getValue(flow)
        val reopened = store.load(flow, personal)
        val changes = reviewedModelChanges(personal, reopened)
        assertEquals(1, changes.size)
        val change = changes.single()
        assertEquals("Pinned coder", change.reviewedLabel)
        assertEquals("coder (custom model)", change.effectiveLabel)
        assertEquals(pinned.sha256, change.reviewedSha256)
        assertEquals(custom.sha256, change.effectiveSha256)
        assertEquals("https://downloads.example:8443", change.source)
        assertEquals("https://downloads.example:8443",
            change.changes.first { it.label == "Model source" }.effective)
        assertFalse(change.toString().contains("secret"))
        assertFalse(change.toString().contains("/private/"))
        assertEquals("4096", change.changes.first { it.label == "Context window (tokens)" }.reviewed)
        assertEquals("2048", change.changes.first { it.label == "Context window (tokens)" }.effective)
        assertEquals("0.7", change.changes.first { it.label == "Temperature" }.effective)
        assertEquals("0.8", change.changes.first { it.label == "Top P" }.effective)

        // The same gate is used for Download, file selection and Start.
        assertFalse(reviewedModelsAccepted(true, personal, reopened, null))
        assertFalse(reviewedModelsAccepted(true, personal, reopened, personal.models))
        assertTrue(reviewedModelsAccepted(true, personal, reopened, reopened.models))
        val configured = JSONObject(reopened.configuration(mapOf("coder" to "/local/verified-custom.gguf")))
            .getJSONObject("models").getJSONObject("coder")
        assertEquals(custom.sha256, configured.getString("sha256"))
        assertEquals(custom.ctx, configured.getInt("ctx"))
        assertEquals(custom.temperature, configured.getDouble("temperature"), 0.0)
        assertEquals(custom.topP, configured.getDouble("topP"), 0.0)
        assertEquals(storedBytes, saved.getValue(flow))

        // Saving other effective values invalidates prior UI approval.
        val changedSampling = reopened.copy(models = mapOf("coder" to custom.copy(temperature = 0.9)))
        assertFalse(reviewedModelsAccepted(true, personal, changedSampling, reopened.models))

        // A fresh review can explicitly restore the manifest's original pins.
        store.restore(flow)
        val restored = store.load(flow, personal)
        assertEquals(personal, restored)
        assertTrue(reviewedModelChanges(personal, restored).isEmpty())
        assertTrue(reviewedModelsAccepted(true, personal, restored, null))
    }

    @Test fun sameDigestSamplingAndSameHostUrlChangesRemainVisibleAndRequireReview() {
        val personal = defaults.copy(connections = emptyMap())
        val pinned = personal.models.getValue("coder")
        val sampling = personal.copy(models = mapOf("coder" to pinned.copy(temperature = 0.6)))
        val samplingChange = reviewedModelChanges(personal, sampling).single()
        assertEquals(pinned.sha256, samplingChange.effectiveSha256)
        assertEquals(listOf(ModelSettingChange("Temperature", "0.2", "0.6")), samplingChange.changes)
        assertFalse(reviewedModelsAccepted(true, personal, sampling, null))
        assertTrue(reviewedModelsAccepted(true, personal, sampling, sampling.models))
        assertTrue(reviewedModelsAccepted(false, personal, sampling, null)) // ordinary or owner-configured operator setup

        val alternateSource = sampling.copy(models = mapOf("coder" to
            sampling.models.getValue("coder").copy(url = "https://example.com/secret-file?signature=private")))
        val sourceChange = reviewedModelChanges(personal, alternateSource).single()
        assertEquals("https://example.com (URL changed)", sourceChange.changes.first { it.label == "Model source" }.effective)
        assertFalse(sourceChange.toString().contains("secret-file"))
        assertFalse(sourceChange.toString().contains("signature"))
        assertFalse(reviewedModelsAccepted(true, personal, alternateSource, sampling.models))
    }

    @Test fun samplingAndEndpointChangesKeepModelIdentityAndPinnedAuth() {
        val changed = defaults.copy(
            title = "Ignored replacement title",
            models = mapOf("coder" to defaults.models.getValue("coder").copy(label = "Ignored label", temperature = 1.0)),
            connections = mapOf("browser" to ConnectionRequirement("https://other.example/mcp", "bearer", null)),
        )
        val applied = FlowSetupOverrides.parse(FlowSetupOverrides.between(defaults, changed).toJson(), defaults).applyTo(defaults)
        assertEquals(defaults.title, applied.title)
        assertEquals(defaults.models.getValue("coder").sha256, applied.models.getValue("coder").sha256)
        assertEquals("Pinned coder", applied.models.getValue("coder").label)
        assertEquals("Pinned coder", applied.modelDisplayLabel("coder", defaults))
        assertEquals(1.0, applied.models.getValue("coder").temperature, 0.0)
        assertEquals("oauth", applied.connections.getValue("browser").auth)
        assertEquals("https://example.com/issuer", applied.connections.getValue("browser").issuerUrl)
    }

    @Test fun directOnlySetupKeepsConnectionOverridesWithoutModelPaths() {
        val direct = FlowSetup.parse("""{"format":"trollm.flow-setup.v1","title":"Direct read","models":{},"connections":{"browser":{"url":"https://example.com/mcp","auth":"oauth","issuerUrl":"https://example.com/issuer"}}}""")
        val saved = mutableMapOf<String, String>()
        val store = FlowSetupOverrideStore({ saved[it] }, { key, value ->
            if (value == null) saved.remove(key) else saved[key] = value
            true
        })
        store.save(flow, direct, direct.copy(connections = mapOf("browser" to
            direct.connections.getValue("browser").copy(url = "https://other.example/mcp"))))
        val effective = store.load(flow, direct)
        assertTrue(effective.models.isEmpty())
        assertEquals("oauth", effective.connections.getValue("browser").auth)
        val configuration = JSONObject(effective.configuration(emptyMap()))
        assertEquals(0, configuration.getJSONObject("models").length())
        assertEquals("https://other.example/mcp", configuration.getJSONObject("connections").getJSONObject("browser").getString("url"))
    }

    @Test fun staleUnknownAndMalformedStoredEntriesFailWithoutSilentFallback() {
        val valid = FlowSetupOverrides.between(defaults, defaults.copy(models = mapOf("coder" to
            defaults.models.getValue("coder").copy(temperature = 0.5)))).toJson()
        val unknownSlot = JSONObject(valid).also { root ->
            val models = root.getJSONObject("models")
            models.put("missing-slot", models.remove("coder"))
        }.toString()
        val unknownConnection = """{"version":1,"models":{},"connections":{"missing":{"url":"https://example.com/mcp"}}}"""
        val fractional = JSONObject(valid).also { it.getJSONObject("models").getJSONObject("coder").put("ctx", 1.5) }.toString()
        val textSize = JSONObject(valid).also { it.getJSONObject("models").getJSONObject("coder").put("sizeBytes", "100") }.toString()
        for (json in listOf("broken-json", unknownSlot, unknownConnection, fractional, textSize,
            """{"version":2,"models":{},"connections":{}}""",
            """{"version":1,"models":{},"connections":{},"title":"unexpected"}""")) {
            val store = FlowSetupOverrideStore({ json }, { _, _ -> fail("Load must not rewrite invalid settings"); false })
            fails { store.load(flow, defaults) }
        }
    }

    @Test fun invalidOverridesCannotBeSavedAndPersistenceFailuresAreReported() {
        var writes = 0
        val store = FlowSetupOverrideStore({ null }, { _, _ -> writes++; true })
        for (model in listOf(
            defaults.models.getValue("coder").copy(url = "http://example.com/model"),
            defaults.models.getValue("coder").copy(url = "https://user:secret@example.com/model"),
            defaults.models.getValue("coder").copy(url = "https://example.com/model#fragment"),
            defaults.models.getValue("coder").copy(sizeBytes = 0),
            defaults.models.getValue("coder").copy(sha256 = "not-a-hash"),
            defaults.models.getValue("coder").copy(topP = Double.NaN),
        )) fails { store.save(flow, defaults, defaults.copy(models = mapOf("coder" to model))) }
        fails { store.save(flow, defaults, defaults.copy(connections = mapOf("browser" to
            defaults.connections.getValue("browser").copy(url = "https://example.com/mcp#fragment")))) }
        fails { store.save("../flow", defaults, defaults) }
        assertEquals(0, writes)
        val unavailable = FlowSetupOverrideStore({ null }, { _, _ -> false })
        fails { unavailable.save(flow, defaults, defaults) }
        fails { unavailable.restore(flow) }
    }

    @Test fun formDraftRejectsNonNumericAndOutOfRangeValuesWithoutChangingDefaults() {
        val model = defaults.models.getValue("coder")
        val draft = ModelOverrideDraft.from(model)
        assertEquals(model, draft.applyTo(model))
        val invalidSize = kotlin.runCatching { draft.copy(sizeBytes = "1.5").applyTo(model) }.exceptionOrNull() as NativeValidationException
        assertEquals(R.string.expected_byte_size_must_be_a_positive, invalidSize.presentation.id)
        val invalidSampling = kotlin.runCatching { draft.copy(topP = "0").applyTo(model) }.exceptionOrNull() as NativeValidationException
        assertEquals(R.string.invalid_sampling_settings, invalidSampling.presentation.id)
        for (invalid in listOf(draft.copy(sizeBytes = "1.5"), draft.copy(ctx = "2147483648"),
            draft.copy(temperature = "NaN"), draft.copy(topP = "0"), draft.copy(ctx = "0"))) {
            fails { invalid.applyTo(model) }
        }
        assertEquals(4096, defaults.models.getValue("coder").ctx)
    }
}
