package com.trollm.app

import android.content.Context
import android.system.Os
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

// Android's plural selector takes an Int. Preserve the integer plural
// categories used by the supported locales, including exact millions.
// Only the selector is reduced. The displayed byte count remains a Long.
internal fun benchmarkByteQuantity(bytes: Long): Int {
    require(bytes >= 0)
    return if (bytes <= Int.MAX_VALUE) bytes.toInt() else (1_000_000L + bytes % 1_000_000L).toInt()
}

internal data class BenchmarkModelSpace(
    val missingBytes: Long,
    val externalNeeded: Long,
    val externalAvailable: Long,
    val internalAvailable: Long,
) {
    val enough: Boolean get() = externalAvailable >= externalNeeded && internalAvailable >= BENCHMARK_RESULTS_SPACE
}

internal data class SummaryBenchmarkPreparationState(
    val checked: Boolean = false,
    val models: Map<String, ModelDownloadCoordinator.State> = emptyMap(),
    val verifying: String? = null,
    val batch: Boolean = false,
    val transferFailed: Boolean = false,
    val space: BenchmarkModelSpace? = null,
) {
    val paths: Map<String, String> get() = models.mapNotNull { (id, state) -> state.path?.let { id to it } }.toMap()
    val inspectionFailed: Boolean get() = checked && space == null

    fun afterInspection(states: Map<String, ModelDownloadCoordinator.State>, storage: BenchmarkModelSpace?) =
        copy(checked = true, verifying = null, models = if (storage == null) emptyMap() else states, space = storage)
}

/** A preparation choice survives activity recreation. Android DownloadManager
 * owns any launched transfer; a cold process requires a fresh explicit batch
 * choice for the remaining files. No weight transfers happen during runs. */
internal class SummaryBenchmarkPreparation private constructor(context: Context, private val profile: SummaryBenchmarkProfile) {
    private val app = context.applicationContext
    private val coordinator get() = ModelDownloadCoordinator.get(app)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val access = Mutex()
    private val cancelled = AtomicBoolean(false)
    private val mutable = MutableStateFlow(SummaryBenchmarkPreparationState())
    val state = mutable.asStateFlow()
    private var refreshJob: Job? = null

    @Synchronized
    fun refresh() {
        if (!mutable.value.batch && refreshJob?.isActive != true) refreshJob = scope.launch { inspect() }
    }

    private suspend fun inspect(): Map<String, ModelDownloadCoordinator.State> = access.withLock {
        try {
            val models = coordinator.inspectBenchmark(profile.setup) { id -> mutable.update { it.copy(verifying = id) } }
            val available = space(models)
            mutable.update { it.afterInspection(models, available) }
            models
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // A failed inspection must not keep displaying "checking", claim
            // files are missing, or offer an action based on stale paths.
            mutable.update { it.afterInspection(emptyMap(), null) }
            emptyMap()
        }
    }

    @Synchronized
    fun downloadMissing(allowMetered: Boolean) {
        if (mutable.value.batch || SummaryBenchmarkLauncher.active) return
        cancelled.set(false)
        mutable.update { it.copy(batch = true, transferFailed = false) }
        scope.launch {
            var owned: Pair<ModelRequirement, Long>? = null
            try {
                var states = inspect()
                check(states.keys == profile.models.keys)
                check(mutable.value.space?.enough == true)
                // A transfer restored from a previous process may belong to
                // a later configuration. Let the system finish it before
                // enqueuing another file. It retains its original ownership.
                while (states.values.any { it.downloading }) {
                    val transferring = states.entries.first { it.value.downloading }.key
                    val model = profile.models.getValue(transferring)
                    owned = coordinator.benchmarkTransferId(model)?.let { model to it }
                    if (cancelled.get()) break
                    delay(1_000)
                    states = inspect()
                    check(states.keys == profile.models.keys)
                }
                if (cancelled.get()) owned?.let { (pin, transfer) -> coordinator.cancelOwned(pin, transfer) }
                owned = null
                for ((id, model) in remainingModelDownloads(profile.models, states.filterValues { it.path != null }.keys)) {
                    if (cancelled.get()) break
                    var current = states.getValue(id)
                    if (current.path == null && !current.downloading) {
                        val transfer = coordinator.downloadOwned(model, ModelDownloadPolicy(allowMetered), benchmark = true)
                        if (transfer != null) owned = model to transfer
                    }
                    // Existing transfers can be observed without taking ownership.
                    while (!cancelled.get()) {
                        states = inspect()
                        check(states.keys == profile.models.keys)
                        current = states.getValue(id)
                        if (current.path != null) break
                        check(current.downloading)
                        delay(1_000)
                    }
                    if (cancelled.get()) owned?.let { (pin, transfer) -> coordinator.cancelOwned(pin, transfer) }
                    owned = null
                }
            } catch (_: Exception) {
                mutable.update { it.copy(transferFailed = !cancelled.get()) }
            } finally {
                if (cancelled.get()) owned?.let { (pin, transfer) -> runCatching { coordinator.cancelOwned(pin, transfer) } }
                inspect()
                mutable.update { it.copy(batch = false, verifying = null) }
            }
        }
    }

    fun cancel() { cancelled.set(true) }

    suspend fun cleanup(remove: Set<String>? = null) = access.withLock {
        check(!mutable.value.batch)
        coordinator.benchmarkCleanup(profile, remove)
    }

    private fun space(models: Map<String, ModelDownloadCoordinator.State>): BenchmarkModelSpace {
        val external = requireNotNull(app.getExternalFilesDir("models"))
        val internal = app.filesDir
        val missing = profile.models.entries.sumOf { (id, model) ->
            val state = models[id]
            if (state?.path != null) 0L else (model.sizeBytes - (state?.downloaded ?: 0L)).coerceAtLeast(0)
        }
        val shared = runCatching { Os.stat(external.absolutePath).st_dev == Os.stat(internal.absolutePath).st_dev }.getOrDefault(true)
        val transferSpace = if (missing > 0) missing + MODEL_SPACE_HEADROOM else 0L
        val externalNeeded = transferSpace + if (shared) BENCHMARK_RESULTS_SPACE else 0L
        return BenchmarkModelSpace(missing, externalNeeded, external.usableSpace, internal.usableSpace)
    }

    companion object {
        @Volatile private var instance: SummaryBenchmarkPreparation? = null
        fun get(context: Context, profile: SummaryBenchmarkProfile): SummaryBenchmarkPreparation = instance ?: synchronized(this) {
            instance ?: SummaryBenchmarkPreparation(context, profile).also { instance = it }
        }
    }
}
