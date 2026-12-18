package com.trollm.app

import android.content.Context
import java.security.MessageDigest
import org.json.JSONObject

internal data class EmbeddedBuildIdentity(val editorRevision: String, val perfettoRevision: String) {
    companion object {
        private const val MAX_INVENTORY_BYTES = 128 * 1024
        private const val MAX_ASSETS = 512
        private const val MAX_ASSET_BYTES = 96L * 1024 * 1024
        private val digestSyntax = Regex("[a-f0-9]{64}")
        private val viewerRevision = Regex("v[0-9]+(?:\\.[0-9]+)+-[a-f0-9]{7,64}")
        private val pathSyntax = Regex("[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")
        private val workerPath = Regex("editor/assets/flow\\.worker-[A-Za-z0-9_-]+\\.js")
        private val productVersion = Regex("-preview\\.[1-9][0-9]?$")

        private data class Asset(val path: String, val bytes: Long, val sha256: String)

        /** Read one build-generated inventory on explicit diagnostic admission.
         * APK/AAB package verification authenticates the listed asset bytes.
         * Recompute the editor inventory pin and require the viewer revision to
         * match the actual versioned viewer entries. No asset-tree traversal.
         */
        fun read(context: Context): EmbeddedBuildIdentity? = runCatching {
            val bytes = context.assets.open("embedded/inventory.json").use { input ->
                input.readNBytes(MAX_INVENTORY_BYTES + 1)
            }
            val version = if (context.packageName == "com.trollm.app.preview") {
                BuildConfig.VERSION_NAME.replace(productVersion, "")
            } else BuildConfig.VERSION_NAME
            parse(bytes, version)
        }.getOrNull()

        internal fun parse(bytes: ByteArray, expectedVersion: String): EmbeddedBuildIdentity? = runCatching {
            require(bytes.isNotEmpty() && bytes.size <= MAX_INVENTORY_BYTES)
            val inventory = JSONObject(bytes.toString(Charsets.UTF_8))
            require(inventory.opt("format") == 1 && inventory.opt("version") == expectedVersion)
            val editor = inventory.getString("editorRevision")
            val viewer = inventory.getString("perfettoRevision")
            require(digestSyntax.matches(editor) && viewer.length <= 64 && viewerRevision.matches(viewer))
            val files = inventory.getJSONArray("files")
            require(files.length() in 1..MAX_ASSETS)
            val paths = HashSet<String>()
            var total = 0L
            val assets = (0 until files.length()).map { i ->
                val file = files.getJSONObject(i)
                val path = file.getString("path")
                val size = when (val value = file.opt("bytes")) {
                    is Int -> value.toLong()
                    is Long -> value
                    else -> error("Invalid embedded asset length")
                }
                val hash = file.getString("sha256")
                require(path.length <= 512 && pathSyntax.matches(path) &&
                    path.split('/').none { it == "." || it == ".." } &&
                    (path.startsWith("editor/") || path.startsWith("perfetto/")) &&
                    paths.add(path) && size in 1..MAX_ASSET_BYTES && digestSyntax.matches(hash))
                total += size
                require(total <= MAX_ASSET_BYTES)
                Asset(path, size, hash)
            }
            require(paths.containsAll(listOf(
                "editor/index.html", "editor/editor/trollm-flow.wasm", "editor/editor/text-summary.tar",
                "perfetto/index.html", "perfetto/loader.js", "perfetto/LICENSE.txt",
            )) && paths.count { workerPath.matches(it) } == 1)
            val viewerHeader = setOf("perfetto/index.html", "perfetto/loader.js", "perfetto/LICENSE.txt")
            val viewerAssets = assets.filter { it.path.startsWith("perfetto/") && it.path !in viewerHeader }
            require(viewerAssets.isNotEmpty() && viewerAssets.all { it.path.startsWith("perfetto/$viewer/") } &&
                listOf("frontend_bundle.js", "trace_processor.wasm", "trace_processor_memory64.wasm").all { leaf ->
                    viewerAssets.any { it.path.endsWith("/$leaf") }
                })
            val hasher = MessageDigest.getInstance("SHA-256")
            hasher.update("trollm.android-embedded-editor.v1\u0000".toByteArray(Charsets.UTF_8))
            assets.filter { it.path.startsWith("editor/") }.sortedBy { it.path }.forEach { asset ->
                hasher.update("${asset.path}\t${asset.bytes}\t${asset.sha256}\n".toByteArray(Charsets.UTF_8))
            }
            val actual = hasher.digest().joinToString("") { "%02x".format(it) }
            require(actual == editor)
            EmbeddedBuildIdentity(editor, viewer)
        }.getOrNull()
    }
}
