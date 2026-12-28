package com.trollm.app

import android.app.DownloadManager
import android.content.Context
import android.net.Uri
import android.os.Environment
import android.system.Os
import android.system.OsConstants
import java.io.File
import org.json.JSONObject
import uniffi.trollm_uniffi.SummaryBenchmarkCleanup
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

/** The system owns transfers; this process only reconciles and verifies results. */
class ModelDownloadCoordinator private constructor(context: Context) {
    private val app = context.applicationContext
    private val downloads = requireNotNull(app.getSystemService(DownloadManager::class.java)) {
        nativeString(R.string.android_downloadmanager_is_unavailable, english = "Android DownloadManager is unavailable.")
    }
    private val preferences = app.getSharedPreferences("model-downloads-v1", Context.MODE_PRIVATE)
    private val lock = Mutex()
    private val root: File
        get() = requireNotNull(app.getExternalFilesDir("models")) { "Model storage is unavailable." }

    data class State(
        val path: String? = null,
        val downloaded: Long = 0,
        val total: Long = 0,
        val downloading: Boolean = false,
        private val originalMessage: String? = null,
        val transferPhase: ModelTransferPhase? = null,
    ) {
        val message: String? get() = originalMessage?.let(::modelDownloadErrorText)
    }

    private data class Transfer(val status: Int, val bytes: Long, val reason: Int)

    private fun transfer(id: Long): Transfer? = downloads.query(DownloadManager.Query().setFilterById(id))?.use { cursor ->
        if (!cursor.moveToFirst()) null else Transfer(
            cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS)),
            cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR)).coerceAtLeast(0),
            cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON)),
        )
    }

    private fun error(hash: String, message: String) {
        preferences.edit().putString("error.$hash", message).commit()
    }

    private fun downloadError(hash: String): String? = preferences.getString("error.$hash", null)

    private fun removeOrphanedPartials() {
        val tracked = preferences.all.filterKeys { it.startsWith("download.") }.values.filterIsInstance<Long>().toSet()
        val orphaned = mutableListOf<Long>()
        var unidentified = false
        // Query exposes only downloads owned by this application. Bound work even
        // if a future app feature leaves a large DownloadManager history.
        val rowsCursor = downloads.query(DownloadManager.Query())
            ?: throw ModelPreparationException("Could not inspect existing Android downloads.")
        rowsCursor.use { cursor ->
            var rows = 0
            while (cursor.moveToNext()) {
                ready(++rows <= 512, "Too many download records to reconcile safely.")
                val id = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_ID))
                if (id in tracked) continue
                val localUri = cursor.getString(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_LOCAL_URI))
                if (ModelFiles.isUntrackedPartial(id, tracked, localUri, root)) {
                    orphaned.add(id)
                } else if (localUri == null) {
                    val status = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                    if (status == DownloadManager.STATUS_PENDING || status == DownloadManager.STATUS_RUNNING || status == DownloadManager.STATUS_PAUSED) unidentified = true
                }
            }
        }
        orphaned.forEach { downloads.remove(it) }
        ready(!unidentified, "A pending download has no identifiable destination yet. Try again after Android updates its status.")
    }

    private fun forgetTransfer(hash: String) {
        val id = preferences.getLong("download.$hash", -1)
        if (id >= 0) downloads.remove(id)
        preferences.edit().remove("download.$hash").remove("size.$hash").remove("metered.$hash")
            .remove("benchmark-transfer.$hash").commit()
    }

    private fun receiptMatches(model: ModelRequirement): File? {
        val path = preferences.getString("verified.${model.sha256}.path", null) ?: return null
        val file = File(path)
        val allowed = file.canonicalFile.parentFile == root.canonicalFile ||
            file.canonicalFile.parentFile == File(app.filesDir, "trollm/models").canonicalFile
        if (!allowed || !file.isFile || file.length() != model.sizeBytes ||
            preferences.getLong("verified.${model.sha256}.size", -1) != file.length() ||
            preferences.getLong("verified.${model.sha256}.mtime", -1) != file.lastModified()
        ) return null
        // Code 94 did not record a file identity. Reverify its exclusive
        // downloads once without assuming a checksum proves ownership.
        val verified = preferences.getString("verified.${model.sha256}.file", null)
        if (verified != null) {
            if (verified.isBlank() || verified != benchmarkFileIdentity(file)) return null
        } else if (preferences.getBoolean("benchmark-exclusive.${model.sha256}", false)) return null
        return file
    }

    private fun receipt(
        hash: String, file: File, checked: ModelFileSnapshot,
        claim: BenchmarkFileStamp? = null, published: Boolean = false,
    ) {
        // Store exactly the file we checked. A successful read of an old
        // file descriptor says nothing about a replacement at this path.
        val current = checked.confirm(modelFileSnapshot(file), published)
        val edit = preferences.edit().putString("verified.$hash.path", current.cachePath)
            .putLong("verified.$hash.size", current.metadata.size)
            .putLong("verified.$hash.mtime", current.metadata.modifiedMs)
            .putString("verified.$hash.file", current.stamp?.identity.orEmpty())
            .remove("error.$hash")
        // A surviving transfer ID alone cannot establish that an existing
        // final was installed by that transfer.
        val acquired = published && benchmarkOwnsVerifiedTransfer(
            preferences.getLong("benchmark-transfer.$hash", -1), preferences.getLong("download.$hash", -1),
            file.canonicalFile == File(root.canonicalFile, "$hash.gguf"),
        )
        if (acquired || preferences.getBoolean("benchmark-exclusive.$hash", false)) {
            val ownership = benchmarkOwnershipAfterVerification(
                if (published) checked.stamp else claim, current.stamp, published, acquired,
            )
            // An empty ownership stamp permanently retains this file, even
            // after another successful checksum check or a process restart.
            edit.putBoolean("benchmark-exclusive.$hash", true)
                .putString("benchmark-file.$hash", ownership.orEmpty())
        }
        edit.commit()
    }

    /** Consume the original claim before hashing. Only a stable, matching
     * file may regain it. An interrupted check or a replacement must never
     * turn an updated readiness receipt into fresh deletion authority. */
    private fun claimForReverification(model: ModelRequirement, file: File): BenchmarkFileStamp? {
        val hash = model.sha256
        if (!preferences.getBoolean("benchmark-exclusive.$hash", false)) return null
        val prior = preferences.getString("benchmark-file.$hash", null)
        if (prior == "") return null
        if (!preferences.edit().putString("benchmark-file.$hash", "").commit()) return null
        if ((prior == null && preferences.contains("verified.$hash.file")) ||
            preferences.contains("download.$hash") || preferences.contains("benchmark-transfer.$hash") ||
            file.canonicalFile != File(root.canonicalFile, "$hash.gguf") || file.length() != model.sizeBytes) return null
        val stamp = benchmarkFileStamp(file) ?: return null
        val recorded = BenchmarkFileMetadata(preferences.getString("verified.$hash.path", null),
            preferences.getLong("verified.$hash.size", -1), preferences.getLong("verified.$hash.mtime", -1))
        val observed = BenchmarkFileMetadata(file.canonicalPath, file.length(), file.lastModified())
        return benchmarkReverificationClaim(prior, stamp, recorded, observed)
    }

    // Any ordinary flow's model inspection relinquishes exclusivity, even
    // when the owner only reviewed setup and did not start inference.
    private fun protectSharedModels(hashes: Iterable<String>) {
        val edit = preferences.edit()
        hashes.forEach { hash ->
            edit.remove("benchmark-transfer.$hash").remove("benchmark-exclusive.$hash")
                .remove("benchmark-file.$hash")
        }
        edit.commit()
    }

    // Reconcile transfers started on a different setup screen as well. The ID,
    // expected hash and byte count are app-owned; broadcasts supply no metadata.
    private suspend fun reconcileOtherTransfers(setup: FlowSetup) {
        val current = setup.models.values.map { it.sha256 }.toSet()
        for ((key, value) in preferences.all.filterKeys { it.startsWith("download.") }) {
            val hash = key.removePrefix("download.")
            if (hash in current || !canVerifyModelFile(hash, BuildConfig.BITNET_I2S)) continue
            val id = value as? Long ?: continue
            val item = transfer(id)
            if (item != null && item.status != DownloadManager.STATUS_FAILED && item.status != DownloadManager.STATUS_SUCCESSFUL) continue
            try {
                check(item?.status == DownloadManager.STATUS_SUCCESSFUL)
                val expectedSize = preferences.getLong("size.$hash", -1)
                val final = File(root, "$hash.gguf")
                val candidate = if (final.exists()) final else File(root, "$hash.download")
                verifyDownload(candidate, final, expectedSize, hash)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                error(hash, "Previous model download failed verification or transfer. Retry from its setup screen.")
            }
            downloads.remove(id)
            preferences.edit().remove(key).remove("size.$hash").remove("metered.$hash")
                .remove("benchmark-transfer.$hash").commit()
        }
    }

    private suspend fun verifyDownload(
        candidate: File, final: File, size: Long, hash: String, claim: BenchmarkFileStamp? = null,
    ) {
        val coroutine = currentCoroutineContext()
        val checked = verifyModelCandidate(candidate, final, size, hash) { coroutine.ensureActive() }
        receipt(hash, final, checked, claim, published = candidate != final)
    }

    suspend fun inspect(setup: FlowSetup, onVerifying: suspend (String) -> Unit = {}): Map<String, State> =
        setup.inspectModelStorage(BuildConfig.BITNET_I2S) { inspectAvailable(setup, false, onVerifying) }

    internal suspend fun inspectBenchmark(setup: FlowSetup, onVerifying: suspend (String) -> Unit = {}): Map<String, State> =
        setup.inspectModelStorage(BuildConfig.BITNET_I2S) { inspectAvailable(setup, true, onVerifying) }

    private suspend fun inspectAvailable(setup: FlowSetup, benchmark: Boolean, onVerifying: suspend (String) -> Unit): Map<String, State> = withContext(Dispatchers.IO) {
        lock.withLock {
            if (!benchmark) protectSharedModels(setup.models.values.map { it.sha256 })
            removeOrphanedPartials()
            reconcileOtherTransfers(setup)
            val states = linkedMapOf<String, State>()
            for ((slot, model) in setup.models) {
                try {
                    receiptMatches(model)?.let {
                        forgetTransfer(model.sha256)
                        states[slot] = State(path = it.canonicalPath, total = model.sizeBytes)
                    }
                    if (states.containsKey(slot)) continue
                    val final = File(root, "${model.sha256}.gguf")
                    val legacy = File(app.filesDir, "trollm/models/$slot.gguf")
                    val id = preferences.getLong("download.${model.sha256}", -1)
                    val claim = claimForReverification(model, final)
                    if (final.exists()) {
                        val rejected = preferences.getLong("rejected.${model.sha256}.mtime", -1) == final.lastModified() &&
                            preferences.getLong("rejected.${model.sha256}.size", -1) == final.length()
                        if (!rejected) {
                            onVerifying(slot)
                            try {
                                verifyDownload(final, final, model.sizeBytes, model.sha256, claim)
                                states[slot] = State(path = final.canonicalPath, total = model.sizeBytes)
                                forgetTransfer(model.sha256)
                                continue
                            } catch (_: ModelContentMismatch) {
                                // Only a size or digest failure merits repair.
                                // Storage faults and replacements need a fresh check.
                                preferences.edit().putLong("rejected.${model.sha256}.mtime", final.lastModified())
                                    .putLong("rejected.${model.sha256}.size", final.length()).commit()
                            }
                        }
                        forgetTransfer(model.sha256)
                        states[slot] = State(total = model.sizeBytes, originalMessage = "The downloaded model failed verification. Retry replaces the corrupt download.")
                        continue
                    }
                    // Existing legacy weights are only adopted on an exact match.
                    if (legacy.isFile && legacy.length() == model.sizeBytes &&
                        preferences.getLong("legacy-rejected.${model.sha256}.$slot", -1) != legacy.lastModified()
                    ) {
                        onVerifying(slot)
                        try {
                            verifyDownload(legacy, legacy, model.sizeBytes, model.sha256)
                            forgetTransfer(model.sha256)
                            states[slot] = State(path = legacy.canonicalPath, total = model.sizeBytes)
                            continue
                        } catch (_: ModelContentMismatch) {
                            preferences.edit().putLong("legacy-rejected.${model.sha256}.$slot", legacy.lastModified()).commit()
                        }
                    }
                    val transfer = if (id >= 0) transfer(id) else null
                    if (transfer?.status == DownloadManager.STATUS_SUCCESSFUL) {
                        onVerifying(slot)
                        val partial = File(root, "${model.sha256}.download")
                        try {
                            verifyDownload(partial, final, model.sizeBytes, model.sha256)
                            forgetTransfer(model.sha256)
                            states[slot] = State(path = final.canonicalPath, total = model.sizeBytes)
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (_: Exception) {
                            forgetTransfer(model.sha256)
                            error(model.sha256, "Downloaded model failed size/checksum verification or installation. Retry the download.")
                            states[slot] = State(total = model.sizeBytes, originalMessage = downloadError(model.sha256))
                        }
                    } else if (transfer != null && transfer.status != DownloadManager.STATUS_FAILED) {
                        val policy = if (preferences.contains("metered.${model.sha256}"))
                            ModelDownloadPolicy(preferences.getBoolean("metered.${model.sha256}", false)) else null
                        states[slot] = State(downloaded = transfer.bytes, total = model.sizeBytes, downloading = true,
                            transferPhase = when (transfer.status) {
                                DownloadManager.STATUS_PENDING -> ModelTransferPhase.QUEUED
                                DownloadManager.STATUS_PAUSED -> when (transfer.reason) {
                                    DownloadManager.PAUSED_WAITING_FOR_NETWORK, DownloadManager.PAUSED_QUEUED_FOR_WIFI ->
                                        ModelTransferPhase.WAITING_FOR_NETWORK
                                    else -> ModelTransferPhase.PAUSED
                                }
                                else -> ModelTransferPhase.TRANSFERRING
                            },
                            originalMessage = when {
                                root.usableSpace < MODEL_SPACE_HEADROOM || (model.sizeBytes - transfer.bytes).coerceAtLeast(0) > root.usableSpace - MODEL_SPACE_HEADROOM -> "Low free space for the remaining download."
                                policy == null -> "Existing download has no recorded network policy. Cancel and retry to apply this screen's network choice."
                                transfer.status == DownloadManager.STATUS_PENDING -> policy.descriptionEnglish
                                transfer.status == DownloadManager.STATUS_PAUSED -> when (transfer.reason) {
                                    DownloadManager.PAUSED_WAITING_FOR_NETWORK -> policy.waitingMessageEnglish()
                                    DownloadManager.PAUSED_QUEUED_FOR_WIFI -> "Waiting for Wi-Fi or another unmetered network."
                                    else -> "Download paused; Android will retry."
                                }
                                else -> "Downloading. ${policy.descriptionEnglish}"
                            })
                    } else {
                        if (id >= 0) {
                            error(model.sha256, if (transfer == null) "Download is no longer available. Retry." else "Download failed (Android code ${transfer.reason}). Retry.")
                            forgetTransfer(model.sha256)
                        }
                        states[slot] = State(total = model.sizeBytes, originalMessage = downloadError(model.sha256))
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    error(model.sha256, "Could not verify or access this model. Check available storage and retry.")
                    states[slot] = State(total = model.sizeBytes, originalMessage = downloadError(model.sha256))
                }
            }
            states
        }
    }

    /** Admit one transfer globally, including one started for a different flow. */
    suspend fun download(model: ModelRequirement, policy: ModelDownloadPolicy = ModelDownloadPolicy()) {
        downloadOwned(model, policy)
    }

    /** Return the exact transfer ID to callers which own a queued batch. A
     * verified model needs no transfer. Existing callers keep the same API. */
    internal suspend fun downloadOwned(model: ModelRequirement, policy: ModelDownloadPolicy, benchmark: Boolean = false): Long? = withContext(Dispatchers.IO) {
        try {
            lock.withLock {
                model.validate()
                if (!benchmark) protectSharedModels(listOf(model.sha256))
                ready(!model.requiresLocalFile, "This model requires a local GGUF file.")
                model.engine.unavailableReason(BuildConfig.BITNET_I2S)?.let { throw ModelPreparationException(it) }
                removeOrphanedPartials()
                if (receiptMatches(model) != null) return@withLock null
                val blocked = preferences.all.any { (key, value) ->
                    key.startsWith("download.") && transferBlocksNewDownload(key.removePrefix("download."), BuildConfig.BITNET_I2S) {
                        // Query only the retained ID. Completed pilot records and files
                        // remain available for verification after switching builds.
                        val id = value as? Long ?: return@transferBlocksNewDownload true
                        val item = transfer(id)
                        item != null && item.status != DownloadManager.STATUS_SUCCESSFUL && item.status != DownloadManager.STATUS_FAILED
                    }
                }
                ready(!blocked, "Finish or cancel the current model download first.")
                val directory = root.also { ready(it.exists() || it.mkdirs(), "Model storage is unavailable.") }
                ready(Environment.getExternalStorageState(directory) == Environment.MEDIA_MOUNTED, "Model storage is unavailable.")
                val coroutine = currentCoroutineContext()
                val before = modelFileSnapshot(File(directory, "${model.sha256}.gguf"))
                val validFinal = ModelFiles.repairFinal(directory, model.sizeBytes, model.sha256, ::benchmarkFileIdentity) {
                    coroutine.ensureActive()
                }
                if (validFinal != null) {
                    receipt(model.sha256, validFinal, before)
                    return@withLock null
                }
                preferences.edit().remove("rejected.${model.sha256}.size").remove("rejected.${model.sha256}.mtime").commit()
                val partial = File(directory, "${model.sha256}.download")
                // Only our incomplete target is disposable, never legacy/final weights.
                ready(!partial.exists() || partial.delete(), "Could not remove an incomplete download.")
                val available = directory.usableSpace
                ready(available >= MODEL_SPACE_HEADROOM && model.sizeBytes <= available - MODEL_SPACE_HEADROOM, "Not enough space: the model size plus 256 MiB free is required.")
                val request = DownloadManager.Request(Uri.parse(model.url))
                    .setAllowedOverMetered(policy.allowMetered)
                    .setAllowedOverRoaming(policy.allowRoaming)
                    .setTitle(nativeString(R.string.trollm_model_value, model.label, english = "trollm model: %1\$s"))
                    .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    .setDestinationInExternalFilesDir(app, "models", partial.name)
                val id = downloads.enqueue(request)
                val edit = preferences.edit().putLong("download.${model.sha256}", id).putLong("size.${model.sha256}", model.sizeBytes)
                    .putBoolean("metered.${model.sha256}", policy.allowMetered).remove("error.${model.sha256}")
                if (benchmark) edit.putLong("benchmark-transfer.${model.sha256}", id)
                if (!edit.commit()) {
                    downloads.remove(id)
                    throw ModelPreparationException("Could not persist the model download.")
                }
                id
            }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (failure: ModelPreparationException) {
            error(model.sha256, failure.message ?: "Could not start the download.")
            throw failure
        } catch (failure: Exception) {
            error(model.sha256, "Could not start the model download. Check storage and retry.")
            throw failure
        }
    }

    suspend fun importSelected(model: ModelRequirement, uri: Uri) = withContext(Dispatchers.IO) {
        lock.withLock {
            ready(BuildConfig.DIAGNOSTIC && uri.scheme == "content", "Choose a GGUF with the diagnostic file picker.")
            model.validate()
            protectSharedModels(listOf(model.sha256))
            ready(model.engine.unavailableReason(BuildConfig.BITNET_I2S) == null, "The required model engine is unavailable.")
            ready(preferences.all.keys.none { it.startsWith("download.") }, "Finish or cancel the active download first.")
            val directory = root
            ready(directory.isDirectory || directory.mkdirs(), "Model storage is unavailable.")
            // A process death can leave a private partial. No writer holds it while this lock is held.
            val incomplete = File(directory, ".trollm-local-model.partial")
            if (incomplete.exists()) ready(incomplete.isFile && incomplete.delete(), "Cannot reclaim the incomplete import.")
            ready(directory.usableSpace >= MODEL_SPACE_HEADROOM &&
                model.sizeBytes <= directory.usableSpace - MODEL_SPACE_HEADROOM, "Not enough space for this model import.")
            val coroutine = currentCoroutineContext()
            val file = app.contentResolver.openInputStream(uri)?.use { input ->
                ModelFiles.importVerified(directory, input, model.sizeBytes, model.sha256) { coroutine.ensureActive() }
            } ?: throw ModelPreparationException(nativeString(R.string.cannot_open_the_selected_gguf, english = "Cannot open the selected GGUF."))
            receipt(model.sha256, file, modelFileSnapshot(file))
            preferences.edit().remove("error.${model.sha256}").remove("rejected.${model.sha256}.size")
                .remove("rejected.${model.sha256}.mtime").commit()
            Unit
        }
    }

    suspend fun cancel(model: ModelRequirement) = withContext(Dispatchers.IO) {
        lock.withLock { cancelTransfer(model) }
    }

    internal suspend fun benchmarkTransferId(model: ModelRequirement): Long? = withContext(Dispatchers.IO) {
        lock.withLock {
            val current = preferences.getLong("download.${model.sha256}", -1)
            current.takeIf { it >= 0 && preferences.getLong("benchmark-transfer.${model.sha256}", -1) == it }
        }
    }

    /** A flow may share the transfer while the batch is awaiting a download.
     * Re-read both claims under the lock, even for the original transfer ID. */
    internal suspend fun cancelOwned(model: ModelRequirement, id: Long) = withContext(Dispatchers.IO) {
        lock.withLock {
            val marker = preferences.getLong("benchmark-transfer.${model.sha256}", -1)
            val current = preferences.getLong("download.${model.sha256}", -1)
            if (benchmarkCanCancelTransfer(id, marker, current)) cancelTransfer(model)
        }
    }

    private fun cancelTransfer(model: ModelRequirement): Boolean {
        val id = preferences.getLong("download.${model.sha256}", -1)
        if (id >= 0) downloads.remove(id)
        File(root, "${model.sha256}.download").delete()
        return preferences.edit().remove("download.${model.sha256}").remove("size.${model.sha256}")
            .remove("metered.${model.sha256}").remove("benchmark-transfer.${model.sha256}")
            .putString("error.${model.sha256}", "Download cancelled. You can retry.").commit()
    }

    /** Both preview and confirmed eviction run under the shared transfer lock.
     * The native runtime independently protects installed/run/replay references
     * and restricts deletion to the fixed benchmark's external cache paths. */
    internal suspend fun benchmarkCleanup(profile: SummaryBenchmarkProfile, remove: Set<String>? = null): SummaryBenchmarkCleanup = withContext(Dispatchers.IO) {
        lock.withLock {
            synchronized(modelReferenceLock) { cleanupLocked(profile, remove) }
        }
    }

    private fun cleanupLocked(profile: SummaryBenchmarkProfile, remove: Set<String>?): SummaryBenchmarkCleanup {
        check(!SummaryBenchmarkLauncher.active)
        val owned = profile.models.mapNotNull { (id, model) ->
            val hash = model.sha256
            if ((remove != null && id !in remove) || !preferences.getBoolean("benchmark-exclusive.$hash", false) ||
                preferences.contains("download.$hash")) return@mapNotNull null
            val identity = preferences.getString("benchmark-file.$hash", null) ?: return@mapNotNull null
            if (identity.isEmpty()) return@mapNotNull null
            val file = receiptMatches(model)
            if (file == null || file.canonicalFile != File(root.canonicalFile, "$hash.gguf") ||
                !benchmarkCanDeleteFile(identity, benchmarkFileIdentity(file))) {
                preferences.edit().putString("benchmark-file.$hash", "").commit()
                return@mapNotNull null
            }
            // Keep the original acquisition stamp across both inventories.
            // A second observation of a replacement cannot authorize removal.
            hash to identity
        }.toMap()
        // Chromium's editor IndexedDB is opaque to Android's model store.
        // Preserve all affected models when its private storage exists.
        val editorUncertain = app.dataDir.listFiles()?.any { it.name.startsWith("app_webview") } ?: true
        val replayUncertain = FrozenReplayLaunch.startInFlight || UnconfirmedForeground.ids.value.isNotEmpty() ||
            app.getSharedPreferences("frozen-replay-start", Context.MODE_PRIVATE).contains("id")
        val overrides = runCatching {
            val settings = app.getSharedPreferences("flow-setup-overrides-v1", Context.MODE_PRIVATE)
            settings.all.values.flatMap { value ->
                val models = JSONObject(value as String).getJSONObject("models")
                models.keys().asSequence().map { slot ->
                    models.getJSONObject(slot).getString("sha256").also { require(Regex("[a-f0-9]{64}").matches(it)) }
                }.toList()
            }.distinct()
        }.getOrNull()
        val result = RuntimeHolder.get(app).summaryBenchmarkCleanup(
            owned, overrides.orEmpty(), editorUncertain || replayUncertain || overrides == null, remove != null,
        )
        if (result.removedConfigIds.isNotEmpty()) {
            val edit = preferences.edit()
            result.removedConfigIds.forEach { id ->
                val hash = profile.models.getValue(id).sha256
                check(hash in owned)
                edit.remove("benchmark-exclusive.$hash").remove("benchmark-file.$hash")
                    .remove("verified.$hash.path").remove("verified.$hash.file")
                    .remove("verified.$hash.size").remove("verified.$hash.mtime")
            }
            edit.commit()
        }
        return result
    }

    private fun ready(condition: Boolean, message: String) {
        if (!condition) throw ModelPreparationException(message)
    }

    companion object {
        @Volatile private var instance: ModelDownloadCoordinator? = null
        fun get(context: Context): ModelDownloadCoordinator = instance ?: synchronized(this) {
            instance ?: ModelDownloadCoordinator(context).also { instance = it }
        }
    }
}

/** Only the exact benchmark-owned DownloadManager receipt can mark a newly verified file exclusive. */
internal fun benchmarkOwnsVerifiedTransfer(benchmarkId: Long, currentId: Long, exactExternalFinal: Boolean): Boolean =
    benchmarkId >= 0 && benchmarkId == currentId && exactExternalFinal

internal fun benchmarkCanCancelTransfer(batchId: Long, benchmarkId: Long, currentId: Long): Boolean =
    batchId >= 0 && batchId == benchmarkId && batchId == currentId

/** A same-directory rename may change ctime. The final identity includes
 * both timestamps to match CleanupFile.identity in the native admission path. */
internal data class BenchmarkFileStamp(val stable: String, val changeTime: String) {
    val identity get() = "$stable.$changeTime"
}

private fun benchmarkFileStamp(file: File): BenchmarkFileStamp? = runCatching {
    val stat = Os.lstat(file.absolutePath)
    require(OsConstants.S_ISREG(stat.st_mode) && stat.st_nlink == 1L)
    BenchmarkFileStamp(
        listOf(stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtim.tv_sec, stat.st_mtim.tv_nsec).joinToString("."),
        "${stat.st_ctim.tv_sec}.${stat.st_ctim.tv_nsec}",
    )
}.getOrNull()

private fun benchmarkFileIdentity(file: File): String? = benchmarkFileStamp(file)?.identity

internal data class BenchmarkFileMetadata(val path: String?, val size: Long, val modifiedMs: Long)

internal data class ModelFileSnapshot(val metadata: BenchmarkFileMetadata, val stamp: BenchmarkFileStamp?) {
    // A verified file without an identity can be used for this inspection.
    // Omit its receipt path so every later visit must verify it again.
    val cachePath: String? get() = metadata.path.takeIf { stamp != null }

    fun confirm(current: ModelFileSnapshot, published: Boolean = false): ModelFileSnapshot {
        // Only a rename from the verified partial can change path and ctime.
        val same = if (published) {
            metadata.copy(path = current.metadata.path) == current.metadata && stamp?.stable == current.stamp?.stable
        } else this == current
        check(same) { "Model changed during verification." }
        return current
    }
}

private fun modelFileSnapshot(file: File, stamp: (File) -> BenchmarkFileStamp? = ::benchmarkFileStamp) =
    ModelFileSnapshot(BenchmarkFileMetadata(file.canonicalPath, file.length(), file.lastModified()), stamp(file))

/** The hash is read from an open file. Confirm that the candidate still
 * names that file before publishing it, including on a failed checksum. */
internal fun verifyModelCandidate(
    candidate: File, final: File, size: Long, hash: String,
    stamp: (File) -> BenchmarkFileStamp? = ::benchmarkFileStamp,
    checkCancelled: () -> Unit = {},
): ModelFileSnapshot {
    val before = modelFileSnapshot(candidate, stamp)
    try {
        ModelFiles.verify(candidate, size, hash, checkCancelled)
    } catch (failure: ModelContentMismatch) {
        before.confirm(modelFileSnapshot(candidate, stamp))
        throw failure
    }
    before.confirm(modelFileSnapshot(candidate, stamp))
    if (candidate != final) ModelFiles.publish(candidate, final)
    return before
}

internal fun benchmarkReverificationClaim(
    prior: String?, current: BenchmarkFileStamp, recorded: BenchmarkFileMetadata, observed: BenchmarkFileMetadata,
): BenchmarkFileStamp? {
    if (observed != recorded || observed.path.isNullOrBlank() || observed.size <= 0 || observed.modifiedMs <= 0) return null
    // Only the old benchmark-exclusive receipt lacks a stamp. Migrate
    // it once, subject to a fresh hash and an unchanged ending stamp.
    // An empty stamp, unlike a missing one, means permanently retained.
    return current.takeIf { prior == null || prior == it.identity }
}

internal fun benchmarkOwnershipAfterVerification(
    verified: BenchmarkFileStamp?, current: BenchmarkFileStamp?, published: Boolean, acquired: Boolean,
): String? {
    if (verified == null || current == null) return null
    // Only publication of our verified partial may change ctime. An
    // existing final must match the whole stamp across verification.
    return when {
        published -> current.identity.takeIf { acquired && verified.stable == current.stable }
        else -> current.identity.takeIf { verified == current }
    }
}

internal fun benchmarkCanDeleteFile(verified: String?, current: String?): Boolean =
    !verified.isNullOrBlank() && verified == current
