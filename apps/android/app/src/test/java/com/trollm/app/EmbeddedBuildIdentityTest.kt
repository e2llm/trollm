package com.trollm.app

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class EmbeddedBuildIdentityTest {
    private val editorRevision = "a920333a3e5efd66c59f93f6f3e84a4263b3a2a53dfa1c79528bea2ea72fb4dd"
    private val viewerRevision = "v59.1-1e9c61e98"

    private fun asset(path: String, bytes: Int, hex: String) = JSONObject()
        .put("path", path).put("bytes", bytes).put("sha256", hex.repeat(64))

    private fun inventory(): JSONObject = JSONObject()
        .put("format", 1)
        .put("version", "2.4.0")
        .put("editorRevision", editorRevision)
        .put("perfettoRevision", viewerRevision)
        .put("files", JSONArray(listOf(
            asset("editor/index.html", 6, "a"),
            asset("editor/editor/trollm-flow.wasm", 10, "b"),
            asset("editor/editor/text-summary.tar", 20, "c"),
            asset("editor/assets/flow.worker-abcdefgh.js", 7, "d"),
            asset("perfetto/index.html", 9, "a"),
            asset("perfetto/loader.js", 7, "b"),
            asset("perfetto/LICENSE.txt", 5, "c"),
            asset("perfetto/$viewerRevision/frontend_bundle.js", 100, "d"),
            asset("perfetto/$viewerRevision/trace_processor.wasm", 200, "e"),
            asset("perfetto/$viewerRevision/trace_processor_memory64.wasm", 300, "f"),
        )))

    private fun parse(doc: JSONObject, version: String = "2.4.0") =
        EmbeddedBuildIdentity.parse(doc.toString().toByteArray(Charsets.UTF_8), version)

    @Test fun canonicalDigestMatchesIndependentInventoryChecksum() {
        assertEquals(EmbeddedBuildIdentity(editorRevision, viewerRevision), parse(inventory()))
        val reversed = inventory()
        val files = reversed.getJSONArray("files")
        reversed.put("files", JSONArray((0 until files.length()).reversed().map { files.getJSONObject(it) }))
        assertEquals(EmbeddedBuildIdentity(editorRevision, viewerRevision), parse(reversed))
    }

    @Test fun rejectsWrongVersionsSubstitutedMetadataAndMalformedInventories() {
        assertNull(parse(inventory(), "2.3.0"))
        assertNull(parse(inventory().put("editorRevision", "a".repeat(64))))
        assertNull(parse(inventory().put("perfettoRevision", "v60.0-abcdef123")))
        assertNull(parse(inventory().also { it.remove("editorRevision") }))
        assertNull(parse(inventory().also {
            it.getJSONArray("files").getJSONObject(0).put("sha256", "f".repeat(64))
        }))
        assertNull(parse(inventory().also {
            it.getJSONArray("files").getJSONObject(0).put("bytes", "6")
        }))
        assertNull(parse(inventory().also {
            val files = it.getJSONArray("files")
            files.put(files.getJSONObject(0))
        }))
        assertNull(parse(inventory().also {
            it.getJSONArray("files").put(asset("perfetto/v60.0-abcdef123/extra.js", 4, "a"))
        }))
        assertNull(parse(inventory().also {
            it.getJSONArray("files").put(asset("editor/../escape.js", 4, "a"))
        }))
        assertNull(EmbeddedBuildIdentity.parse(ByteArray(128 * 1024 + 1), "2.4.0"))
    }
}
