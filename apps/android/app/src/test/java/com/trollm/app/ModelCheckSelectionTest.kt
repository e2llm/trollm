package com.trollm.app

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class ModelCheckSelectionTest {
    @Test
    fun usesEffectiveVerifiedWeightsForOnlyTheToolFreeSlot() {
        val requirement = ModelRequirement(
            label = "BitNet test selection",
            url = "urn:sha256:$BITNET_SHA256",
            sha256 = BITNET_SHA256,
            sizeBytes = BITNET_BYTES,
            ctx = 3072,
            temperature = 0.4,
            topP = 0.88,
            engine = ModelEngine.BITNET,
        )
        val verifiedPath = "/private/models/$BITNET_SHA256.gguf"
        val selection = ModelCheckSelection("Chosen model", requirement, verifiedPath)
        assertEquals("Chosen model", selection.displayLabel)
        val custom = selection.copy(label = "coder (custom model)", customSlot = "coder")
        assertEquals("coder (custom model)", custom.displayLabel)
        assertEquals(selection.configuration(), custom.configuration())
        val config = JSONObject(selection.configuration())
        val models = config.getJSONObject("models")
        assertEquals(setOf("reasoner"), models.keys().asSequence().toSet())
        val slot = models.getJSONObject("reasoner")
        assertEquals(requirement.sha256, slot.getString("sha256"))
        assertEquals(verifiedPath, slot.getString("path"))
        assertEquals(requirement.ctx, slot.getInt("ctx"))
        assertEquals(requirement.engine.wireValue, slot.getString("engine"))
        assertEquals(requirement.temperature, slot.getDouble("temperature"), 0.0)
        assertEquals(requirement.topP, slot.getDouble("topP"), 0.0)
        assertEquals(0, config.getJSONObject("connections").length())
        assertFalse(config.has("hostedModels"))
    }
}
