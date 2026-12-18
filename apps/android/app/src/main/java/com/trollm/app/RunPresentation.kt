package com.trollm.app

import uniffi.trollm_uniffi.RunActivityApi
import uniffi.trollm_uniffi.RunPhaseApi
import uniffi.trollm_uniffi.RemoteToolDenialInfo
import uniffi.trollm_uniffi.ForegroundWorkerState
import uniffi.trollm_uniffi.ForegroundWorkerStatus

/** Presentation uses worker ownership, never elapsed silence, to identify interruption. */
data class RunPresentation(
    val text: String,
    val canPause: Boolean,
    val canResume: Boolean,
    val canCancel: Boolean,
    val observeInBackground: Boolean,
    val keepPolling: Boolean,
    val canRetainSourceReport: Boolean = false,
    val details: String? = null,
    val label: String = "Run status",
    val tone: StatusTone = StatusTone.NEUTRAL,
    val activityLabel: String? = null,
    val activityDetail: String? = null,
    val isTerminal: Boolean = false,
)

fun presentRun(
    phase: RunPhaseApi, workerActive: Boolean, activity: RunActivityApi?, requesting: Boolean = false,
    remoteToolDenial: RemoteToolDenialInfo? = null,
): RunPresentation {
    val running = phase is RunPhaseApi.Running
    val paused = phase is RunPhaseApi.Paused
    val interrupted = !workerActive && (running || paused)
    val failure = (phase as? RunPhaseApi.Failed)?.let { presentFailure(it.reason, remoteToolDenial) }
    val text = when {
        interrupted -> "Interrupted — tap Resume to restore saved progress. Models load when needed."
        phase is RunPhaseApi.Succeeded -> "Completed"
        phase is RunPhaseApi.Failed -> requireNotNull(failure).summary
        paused -> "Paused: ${(phase as RunPhaseApi.Paused).reason}"
        else -> when (activity) {
            is RunActivityApi.Starting -> "Starting…"
            is RunActivityApi.VerifyingModel -> "Verifying ${activity.slot} model…"
            is RunActivityApi.LoadingModel -> "Loading ${activity.slot} model…"
            is RunActivityApi.Generating -> "Generating with ${activity.slot}…"
            null -> "Running"
        }
    }
    return RunPresentation(
        text = text,
        canPause = !requesting && workerActive && running,
        canResume = !requesting && (paused || interrupted),
        canCancel = !requesting && workerActive && (running || paused),
        observeInBackground = workerActive && running,
        keepPolling = workerActive,
        canRetainSourceReport = !workerActive,
        details = failure?.details,
        label = when {
            interrupted -> "Interrupted"
            phase is RunPhaseApi.Succeeded -> "Completed"
            phase is RunPhaseApi.Failed -> if (phase.reason == "cancelled") "Cancelled" else "Failed"
            paused -> "Paused"
            else -> "In progress"
        },
        activityLabel = if (!workerActive || !running) null else when (activity) {
            is RunActivityApi.Starting -> "Starting run"
            is RunActivityApi.VerifyingModel -> "Verifying model file"
            is RunActivityApi.LoadingModel -> "Loading model on this phone"
            is RunActivityApi.Generating -> "Generating on this phone"
            null -> "Run in progress"
        },
        activityDetail = if (!workerActive || !running) null else when (activity) {
            is RunActivityApi.VerifyingModel -> activity.slot
            is RunActivityApi.LoadingModel -> activity.slot
            is RunActivityApi.Generating -> activity.slot
            else -> null
        },
        isTerminal = phase is RunPhaseApi.Succeeded || phase is RunPhaseApi.Failed,
        tone = when {
            interrupted || paused -> StatusTone.WARNING
            phase is RunPhaseApi.Succeeded -> StatusTone.SUCCESS
            phase is RunPhaseApi.Failed -> if (phase.reason == "cancelled") StatusTone.NEUTRAL else StatusTone.ERROR
            else -> StatusTone.INFO
        },
    )
}

/** Only a verified native policy decision has a specialized summary.
 * Notifications use fixed text even when model output contained arbitrary identifiers. */
fun presentFailure(reason: String, remoteToolDenial: RemoteToolDenialInfo? = null): UiError =
    if (remoteToolDenial != null) {
        UiError("Remote tools off. Ask the owner to approve remote tools for a new run.")
    } else when (reason) {
        "cancelled" -> UiError("Cancelled")
        "model-error" -> UiError("Failed: the model could not complete this step. Check model setup and technical events.", reason)
        "mcp-unreachable" -> UiError("Failed: a connected service could not be reached. Check the connection and network.", reason)
        "mcp-error" -> UiError("Failed: a tool reported an error. Check technical events before further action.", reason)
        "tool-call-parse" -> UiError("Failed: the tool request could not be accepted. Check technical events.", reason)
        "verification-failed" -> UiError("Failed: the step did not meet its completion requirements. Check technical events.", reason)
        "artifact-io" -> UiError("Failed: run data could not be safely read or saved. Check storage and details before further action.", reason)
        "budget-exhausted" -> UiError("Failed: the run reached an execution limit. Check the flow's limits and technical events.", reason)
        else -> UiError("Failed. Review details and technical events before taking further action.", reason)
    }


internal enum class RunCommand(val pendingText: String) {
    PAUSE("Pause requested. Waiting for the next safe boundary."),
    CANCEL("Cancel requested. Waiting for the worker to stop."),
    RESUME("Resume requested. Waiting for saved progress to reopen.");

    fun acknowledged(phase: RunPhaseApi, workerActive: Boolean, before: ULong, now: ULong): Boolean =
        when (this) {
            PAUSE -> phase !is RunPhaseApi.Running || !workerActive
            CANCEL -> !workerActive
            // A restored UI may still remember an accepted Resume after its worker was lost.
            RESUME -> !workerActive || phase is RunPhaseApi.Failed || phase is RunPhaseApi.Succeeded ||
                phase is RunPhaseApi.Running || now > before
        }
}

/** Accepted commands may be waiting for evidence that will never arrive.
 * Independent cancellation can supersede them after submission has finished. */
internal data class RunCommandControls(
    val regularReady: Boolean,
    val independentCancelGeneration: ULong?,
)

internal fun runCommandControls(
    submitting: RunCommand?,
    accepted: RunCommand?,
    independentlyCancelling: Boolean,
    evidenceUnavailable: Boolean,
    worker: ForegroundWorkerStatus?,
): RunCommandControls {
    val submissionReady = submitting == null && !independentlyCancelling
    val state = worker?.state
    val generation = worker?.generation?.takeIf {
        it != 0uL && submissionReady && evidenceUnavailable &&
            (state == ForegroundWorkerState.ACTIVE || state == ForegroundWorkerState.PAUSED ||
                state == ForegroundWorkerState.UNKNOWN)
    }
    return RunCommandControls(
        regularReady = submissionReady && accepted == null,
        independentCancelGeneration = generation,
    )
}

internal fun showRemoteMutationWarning(denial: RemoteToolDenialInfo?): Boolean =
    denial?.mutationUncertain != false

internal fun runFailureRecovery(starter: BundledStarter?): String? = when (starter) {
    BundledStarter.TEXT_SUMMARY, BundledStarter.CHECK_TOTAL -> null
    BundledStarter.BROWSER_SUMMARY ->
        "This run may already have opened a tab. Check your connected browser before starting another run."
    null ->
        "If this flow can change a connected service, an action may already have taken effect. Check that service before starting another run."
}
