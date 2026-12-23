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
    val label: String = nativeString(R.string.run_status, english = "Run status"),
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
        interrupted -> nativeString(R.string.interrupted_tap_resume_to_restore_saved_progress, english = "Interrupted — tap Resume to restore saved progress. Models load when needed.")
        phase is RunPhaseApi.Succeeded -> nativeString(R.string.completed, english = "Completed")
        phase is RunPhaseApi.Failed -> requireNotNull(failure).displaySummary
        paused -> nativeString(R.string.paused_value, (phase as RunPhaseApi.Paused).reason, english = "Paused: %1\$s")
        else -> when (activity) {
            is RunActivityApi.Starting -> nativeString(R.string.starting, english = "Starting…")
            is RunActivityApi.VerifyingModel -> nativeString(R.string.verifying_value_model, activity.slot, english = "Verifying %1\$s model…")
            is RunActivityApi.LoadingModel -> nativeString(R.string.loading_value_model, activity.slot, english = "Loading %1\$s model…")
            is RunActivityApi.Generating -> nativeString(R.string.generating_with_value, activity.slot, english = "Generating with %1\$s…")
            null -> nativeString(R.string.running, english = "Running")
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
            interrupted -> nativeString(R.string.interrupted, english = "Interrupted")
            phase is RunPhaseApi.Succeeded -> nativeString(R.string.completed, english = "Completed")
            phase is RunPhaseApi.Failed -> if (phase.reason == "cancelled") nativeString(R.string.cancelled, english = "Cancelled") else nativeString(R.string.failed, english = "Failed")
            paused -> nativeString(R.string.paused, english = "Paused")
            else -> nativeString(R.string.workflow_in_progress, english = "In progress")
        },
        activityLabel = if (!workerActive || !running) null else when (activity) {
            is RunActivityApi.Starting -> nativeString(R.string.starting_run, english = "Starting run")
            is RunActivityApi.VerifyingModel -> nativeString(R.string.verifying_model_file, english = "Verifying model file")
            is RunActivityApi.LoadingModel -> nativeString(R.string.loading_model_on_this_phone, english = "Loading model on this phone")
            is RunActivityApi.Generating -> nativeString(R.string.generating_on_this_phone, english = "Generating on this phone")
            null -> nativeString(R.string.run_in_progress, english = "Run in progress")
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
        localizedUiError(R.string.remote_tools_off_ask_the_owner_to, english = "Remote tools off. Ask the owner to approve remote tools for a new run.")
    } else when (reason) {
        "cancelled" -> localizedUiError(R.string.cancelled, english = "Cancelled")
        "model-error" -> localizedUiError(R.string.failed_the_model_could_not_complete_this, english = "Failed: the model could not complete this step. Check model setup and technical events.", details = reason)
        "mcp-unreachable" -> localizedUiError(R.string.failed_a_connected_service_could_not_be, english = "Failed: a connected service could not be reached. Check the connection and network.", details = reason)
        "mcp-error" -> localizedUiError(R.string.failed_a_tool_reported_an_error_check, english = "Failed: a tool reported an error. Check technical events before further action.", details = reason)
        "tool-call-parse" -> localizedUiError(R.string.failed_the_tool_request_could_not_be, english = "Failed: the tool request could not be accepted. Check technical events.", details = reason)
        "verification-failed" -> localizedUiError(R.string.failed_the_step_did_not_meet_its, english = "Failed: the step did not meet its completion requirements. Check technical events.", details = reason)
        "artifact-io" -> localizedUiError(R.string.failed_run_data_could_not_be_safely, english = "Failed: run data could not be safely read or saved. Check storage and details before further action.", details = reason)
        "budget-exhausted" -> localizedUiError(R.string.failed_the_run_reached_an_execution_limit, english = "Failed: the run reached an execution limit. Check the flow's limits and technical events.", details = reason)
        else -> localizedUiError(R.string.failed_review_details_and_technical_events_before, english = "Failed. Review details and technical events before taking further action.", details = reason)
    }


internal enum class RunCommand {
    PAUSE, CANCEL, RESUME;

    val pendingText: String get() = when (this) {
        PAUSE -> nativeString(R.string.pause_requested_waiting_for_the_next_safe, english = "Pause requested. Waiting for the next safe boundary.")
        CANCEL -> nativeString(R.string.cancel_requested_waiting_for_the_worker_to, english = "Cancel requested. Waiting for the worker to stop.")
        RESUME -> nativeString(R.string.resume_requested_waiting_for_saved_progress_to, english = "Resume requested. Waiting for saved progress to reopen.")
    }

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
        nativeString(R.string.this_run_may_already_have_opened_a, english = "This run may already have opened a tab. Check your connected browser before starting another run.")
    null ->
        nativeString(R.string.if_this_flow_can_change_a_connected, english = "If this flow can change a connected service, an action may already have taken effect. Check that service before starting another run.")
}
