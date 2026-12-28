package com.trollm.app

import android.content.Context
import android.content.Intent
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.UUID

internal data class SummaryBenchmarkRequest(
    val campaignId: String?, // null means a separate six-configuration compatibility check
    val paths: Map<String, String>,
) {
    val preflight get() = campaignId == null
}

internal data class SummaryBenchmarkWorker(
    val ticket: String? = null,
    val campaignId: String? = null,
    val preflight: Boolean = false,
    val call: Int? = null,
    val pausing: Boolean = false,
    val pauseReason: BenchmarkPause? = null,
    val campaign: SummaryBenchmarkCampaign? = null,
    val change: Long = 0,
) {
    val active get() = ticket != null
}

/** Service retirement and native return can arrive in either order. The
 * process ticket may be released only after both, so a new explicit launch
 * cannot attach to the old service or overlap its native call. */
internal class SummaryBenchmarkRetirement {
    @Volatile var serviceRetired = false
        private set
    var nativeReturned = false
        private set

    fun returnFromNative(): Boolean {
        nativeReturned = true
        return serviceRetired
    }

    fun retireService(): Boolean {
        serviceRetired = true
        return nativeReturned
    }
}

/** Only explicitly requested in-process work can enter the foreground service.
 * Previous-process intents and stale notification actions cannot start or stop
 * a new campaign. A stop never releases the native worker's lifetime early. */
internal object SummaryBenchmarkLauncher {
    private val mutable = MutableStateFlow(SummaryBenchmarkWorker())
    val worker = mutable.asStateFlow()
    val active get() = mutable.value.active
    private var pending: SummaryBenchmarkRequest? = null
    private var stop: (() -> Unit)? = null

    fun launch(context: Context, request: SummaryBenchmarkRequest) {
        val ticket = synchronized(this) {
            check(!active)
            val id = UUID.randomUUID().toString()
            pending = request.copy(paths = request.paths.toMap())
            mutable.value = SummaryBenchmarkWorker(ticket = id, campaignId = request.campaignId,
                preflight = request.preflight, change = mutable.value.change + 1)
            id
        }
        try {
            context.startForegroundService(Intent(context, SummaryBenchmarkService::class.java)
                .setAction(SummaryBenchmarkService.ACTION_START).putExtra(SummaryBenchmarkService.EXTRA_TICKET, ticket))
        } catch (failure: RuntimeException) {
            finish(ticket, BenchmarkPause.START_ERROR)
            throw failure
        }
    }

    /** A journal recovery or deletion cannot race an explicit launch. */
    @Synchronized
    fun <T> whenIdle(action: () -> T): T? = if (active) null else action()

    @Synchronized
    fun take(ticket: String): SummaryBenchmarkRequest? {
        if (mutable.value.ticket != ticket) return null
        return pending.also { pending = null }
    }

    fun attachStop(ticket: String, action: () -> Unit) {
        val paused = synchronized(this) {
            if (mutable.value.ticket != ticket) return
            stop = action
            mutable.value.pausing
        }
        if (paused) action()
    }

    fun pause(ticket: String? = mutable.value.ticket) {
        val action = synchronized(this) {
            if (ticket == null || mutable.value.ticket != ticket) return
            mutable.value = mutable.value.copy(pausing = true)
            stop
        }
        action?.invoke()
    }

    @Synchronized
    fun update(ticket: String, number: Int? = null, pause: BenchmarkPause? = null, campaign: SummaryBenchmarkCampaign? = null) {
        val value = mutable.value
        if (value.ticket != ticket) return
        mutable.value = value.copy(call = number ?: value.call, pausing = value.pausing || pause != null,
            pauseReason = pause ?: value.pauseReason, campaign = campaign ?: value.campaign, change = value.change + 1)
    }

    @Synchronized
    fun saved(id: String) {
        val value = mutable.value
        if (!value.active && value.campaignId == id && value.pauseReason == BenchmarkPause.STORAGE) {
            mutable.value = value.copy(pauseReason = null)
        }
    }

    @Synchronized
    fun finish(ticket: String, pause: BenchmarkPause?) {
        val value = mutable.value
        if (value.ticket != ticket) return
        pending = null
        stop = null
        mutable.value = SummaryBenchmarkWorker(campaignId = value.campaignId, preflight = value.preflight,
            pauseReason = pause, change = value.change + 1)
    }
}

private const val BENCHMARK_PREFLIGHT_PREFS = "summary-benchmark-preflight-v1"

internal class SummaryBenchmarkPreflight(context: Context, build: SummaryBenchmarkBuild) {
    private val store = context.applicationContext.getSharedPreferences(BENCHMARK_PREFLIGHT_PREFS, Context.MODE_PRIVATE)
    private val prefix = "${build.sourceRevision}.${build.versionCode}."

    fun status(config: String): BenchmarkOutcome? = store.getString(prefix + config, null)?.let { state ->
        runCatching { BenchmarkOutcome.parse(state) }.getOrNull()
    }

    fun save(config: String, outcome: BenchmarkOutcome) {
        check(store.edit().putString(prefix + config, outcome.wire).commit())
    }

    fun read(profile: SummaryBenchmarkProfile, running: Boolean): Map<String, BenchmarkOutcome?> = profile.models.keys.associateWith { config ->
        status(config)?.let { if (it == BenchmarkOutcome.RUNNING && !running) BenchmarkOutcome.INTERRUPTED else it }
    }
}
