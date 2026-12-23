package com.trollm.app

import uniffi.trollm_uniffi.RunPhaseApi
import uniffi.trollm_uniffi.RunSummaryInfo

/** Presentation derived from persisted metadata. Every discovered ID keeps a row. */
data class RunHistoryEntry(
    val id: String,
    val flowTitle: String,
    val flowId: String?,
    val startedAtMs: Long?,
    val status: String,
    val tone: StatusTone = StatusTone.NEUTRAL,
    val badge: String = status,
)

fun historyEntries(
    ids: List<String>,
    summaries: Map<String, RunSummaryInfo>,
    titlesBySha: Map<String, String>,
): List<RunHistoryEntry> = ids.map { id ->
    val summary = summaries[id]
    val flowId = summary?.flowId
    val title = summary?.flowSha256?.let(titlesBySha::get)
    val phase = summary?.phase
    val workerActive = summary?.workerActive == true
    val badge = when (phase) {
        is RunPhaseApi.Running -> if (workerActive) nativeString(R.string.running, english = "Running")
            else nativeString(R.string.interrupted, english = "Interrupted")
        is RunPhaseApi.Paused -> if (workerActive) nativeString(R.string.paused, english = "Paused")
            else nativeString(R.string.history_saved_pause, english = "Saved pause")
        is RunPhaseApi.Succeeded -> nativeString(R.string.completed, english = "Completed")
        is RunPhaseApi.Failed -> if (phase.reason == "cancelled") nativeString(R.string.cancelled, english = "Cancelled")
            else nativeString(R.string.failed, english = "Failed")
        else -> nativeString(R.string.history_status_unavailable, english = "Status unavailable")
    }
    val status = when {
        !workerActive && phase is RunPhaseApi.Running ->
            nativeString(R.string.history_interrupted_resume, english = "Interrupted · Resume")
        !workerActive && phase is RunPhaseApi.Paused ->
            nativeString(R.string.history_saved_pause_resume, english = "Saved pause · Resume")
        else -> badge
    }
    RunHistoryEntry(
        id = id,
        flowTitle = title ?: flowId ?: nativeString(R.string.history_unknown_flow, english = "Unknown flow"),
        flowId = flowId,
        startedAtMs = summary?.startedAtMs?.takeIf { it > 0uL && it <= Long.MAX_VALUE.toULong() }?.toLong(),
        status = status,
        badge = badge,
        tone = when (phase) {
            is RunPhaseApi.Running -> if (summary?.workerActive == true) StatusTone.INFO else StatusTone.WARNING
            is RunPhaseApi.Paused -> StatusTone.WARNING
            is RunPhaseApi.Succeeded -> StatusTone.SUCCESS
            is RunPhaseApi.Failed -> if (phase.reason == "cancelled") StatusTone.NEUTRAL else StatusTone.ERROR
            else -> StatusTone.NEUTRAL
        },
    )
}.sortedWith(compareByDescending<RunHistoryEntry> { it.startedAtMs ?: Long.MIN_VALUE }.thenBy { it.id })
