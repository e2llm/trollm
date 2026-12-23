package com.trollm.app

import java.util.concurrent.CancellationException

/** Presentation only: technical diagnostics remain unchanged, not redacted. */
data class UiError(
    val summary: String,
    val details: String? = null,
    val presentation: List<NativeMessage> = emptyList(),
) {
    val displaySummary: String get() =
        if (presentation.isEmpty()) summary else presentation.map(NativeMessage::text).distinct().joinToString("\n")
}

internal fun localizedUiError(@androidx.annotation.StringRes id: Int, english: String, details: String? = null): UiError =
    UiError(english, details, listOf(nativeMessage(id, english = english)))

enum class UiOperation(@androidx.annotation.StringRes private val title: Int, private val english: String) {
    LOAD_FLOWS(R.string.could_not_load_installed_flows, "Could not load installed flows."),
    INSTALL_STARTERS(R.string.could_not_prepare_the_supplied_flows, "Could not prepare the supplied flows."),
    LOAD_SETUP(R.string.could_not_load_this_flow_s_setup, "Could not load this flow's setup."),
    READ_HISTORY(R.string.could_not_read_some_run_history, "Could not read some run history."),
    PREPARE_INPUT(R.string.check_the_input_fields_before_starting, "Check the input fields before starting."),
    START_RUN(R.string.could_not_start_the_run_check_model, "Could not start the run. Check model setup and connections."),
    SAVE_HISTORY(R.string.the_run_started_but_its_history_entry, "The run started, but its history entry could not be saved."),
    BACKGROUND_PROGRESS(R.string.background_progress_could_not_be_enabled_open, "Background progress could not be enabled. Open the run to check its status."),
    OBSERVE_RUN(R.string.could_not_update_run_progress_the_run, "Could not update run progress. The run may still be active."),
    PAUSE_RUN(R.string.could_not_pause_the_run_check_its, "Could not pause the run. Check its current status."),
    RESUME_RUN(R.string.could_not_resume_the_run_check_its, "Could not resume the run. Check its current status before taking further action."),
    CANCEL_RUN(R.string.could_not_cancel_the_run_it_may, "Could not cancel the run. It may still be active.");

    val summary: String get() = english
    internal val presentation: NativeMessage get() = nativeMessage(title, english = english)
}

fun operationError(operation: UiOperation, failure: Throwable): UiError {
    if (failure is CancellationException) throw failure
    return UiError(operation.summary, failure.message?.takeIf { it.isNotBlank() } ?: failure.javaClass.simpleName, listOf(operation.presentation))
}

fun combineUiErrors(vararg errors: UiError?): UiError? {
    val present = errors.filterNotNull()
    if (present.isEmpty()) return null
    return UiError(present.map { it.summary }.distinct().joinToString("\n"),
        present.joinToString("\n\n") { error -> error.summary + (error.details?.let { "\n$it" } ?: "") },
        present.flatMap { error -> error.presentation.ifEmpty { listOf(NativeMessage(null, english = error.summary)) } })
}

/** Cancellation is lifecycle control, never a user-visible operation failure. */
inline fun <T> catchingOperation(block: () -> T): Result<T> = try {
    Result.success(block())
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (failure: Throwable) {
    Result.failure(failure)
}
