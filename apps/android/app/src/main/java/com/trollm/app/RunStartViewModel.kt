package com.trollm.app

import android.content.Context
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import org.json.JSONObject
import uniffi.trollm_uniffi.DiagnosticArchiveBudget
import uniffi.trollm_uniffi.DiagnosticLevel
import uniffi.trollm_uniffi.TrollmRuntime
import uniffi.trollm_uniffi.VerifiedAndroidRunOptions
import uniffi.trollm_uniffi.VerifiedRunCapture

internal data class RunStartRequest(
    val flowSha: String,
    val sourceInstallation: String?,
    val sourceAssociation: String?,
    val submittedInput: String,
    val originalInput: String,
    val configuration: String?,
    val declaredSource: Boolean,
    val diagnosticLevel: DiagnosticLevel = DiagnosticLevel.OFF,
    val diagnosticBudget: DiagnosticArchiveBudget = DiagnosticArchiveBudget.COMPACT,
    val modelCheck: ModelCheckSelection? = null,
    val verifiedInstallation: String? = null,
    val shareDraftId: String? = null,
    val operatorAttempt: String? = null,
    val operatorRemoteAllowed: Boolean? = null,
    val recordToolCalls: Boolean = false,
)

internal data class RunStartResult(val runId: String, val warning: UiError?)

internal sealed interface RunStartPhase {
    data object Pending : RunStartPhase
    data class Unconfirmed(val diagnostic: String? = null) : RunStartPhase
    data class Started(val result: RunStartResult, val acknowledged: Boolean = false) : RunStartPhase
    data class NotDispatched(val error: UiError) : RunStartPhase
}

internal data class RunStartRecord(val screenKey: String, val phase: RunStartPhase)

private const val START_RECEIPT = "run-start-receipt"

internal class RunStartViewModel(savedState: SavedStateHandle) : ViewModel() {
    private val handoff = RunStartHandoff(
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate),
        restored = savedState.get<ArrayList<String>>(START_RECEIPT),
        persist = { receipt ->
            if (receipt == null) savedState.remove<ArrayList<String>>(START_RECEIPT)
            else savedState[START_RECEIPT] = ArrayList(receipt)
        },
    )
    val record: StateFlow<RunStartRecord?> = handoff.record

    fun start(screenKey: String, context: Context, runtime: TrollmRuntime, request: RunStartRequest): Boolean {
        val application = context.applicationContext
        return handoff.submit(screenKey) { startAndRecord(application, runtime, request, screenKey) }
    }

    fun acknowledge(screenKey: String, runId: String) = handoff.acknowledge(screenKey, runId)

    override fun onCleared() {
        handoff.close()
    }
}

/** Called on the owner's dispatcher. An accepted operation finishes even after the owner closes. */
internal class RunStartHandoff(
    private val scope: CoroutineScope,
    restored: List<String>?,
    private val persist: (List<String>?) -> Unit,
) {
    private val latest = MutableStateFlow(restoreRunStart(restored))
    val record = latest.asStateFlow()
    private var closed = false

    fun submit(screenKey: String, operation: suspend () -> RunStartResult): Boolean {
        val current = latest.value
        val phase = current?.phase
        if (closed || phase == RunStartPhase.Pending ||
            (phase is RunStartPhase.Started && !phase.acknowledged) ||
            (phase is RunStartPhase.Unconfirmed && current?.screenKey == screenKey)) return false

        val initialError = persistReceipt(listOf(screenKey), nativeMessage(R.string.could_not_save_the_start_request_on, english = "Could not save the start request on this device."))
        if (initialError != null) {
            latest.value = RunStartRecord(screenKey, RunStartPhase.NotDispatched(initialError))
            return false
        }
        latest.value = RunStartRecord(screenKey, RunStartPhase.Pending)
        scope.launch {
            try {
                catchingOperation { operation() }
                    .onSuccess { result ->
                        val receiptError = persistReceipt(
                            listOf(screenKey, result.runId),
                            nativeMessage(R.string.the_run_started_but_its_navigation_receipt, english = "The run started, but its navigation receipt could not be saved."),
                        )
                        latest.value = RunStartRecord(screenKey, RunStartPhase.Started(result.copy(
                            warning = if (receiptError == null) result.warning else combineUiErrors(result.warning, receiptError),
                        )))
                    }
                    .onFailure { failure ->
                        val rejectedPhase = if (failure is StartPreflightRejected) {
                            val rejected = operationError(UiOperation.START_RUN, failure.original)
                            val receiptError = persistReceipt(null, nativeMessage(R.string.could_not_clear_the_start_request_s, english = "Could not clear the start request's receipt."))
                            RunStartPhase.NotDispatched(
                                if (receiptError == null) rejected else checkNotNull(combineUiErrors(rejected, receiptError)),
                            )
                        } else {
                            // The bridge can fail after allocating the run. Preserve the pending receipt.
                            RunStartPhase.Unconfirmed(operationError(UiOperation.START_RUN, failure).details)
                        }
                        latest.value = RunStartRecord(screenKey, rejectedPhase)
                    }
            } catch (cancelled: CancellationException) {
                latest.value = RunStartRecord(screenKey, RunStartPhase.Unconfirmed())
                throw cancelled
            } finally {
                if (closed) scope.cancel()
            }
        }
        return true
    }

    fun acknowledge(screenKey: String, runId: String) {
        val current = latest.value ?: return
        val phase = current.phase as? RunStartPhase.Started ?: return
        if (current.screenKey != screenKey || phase.result.runId != runId || phase.acknowledged) return
        val receiptError = persistReceipt(null, nativeMessage(R.string.could_not_clear_the_run_s_navigation, english = "Could not clear the run's navigation receipt."))
        val result = phase.result
        val warning = if (receiptError == null) result.warning else combineUiErrors(result.warning, receiptError)
        latest.value = current.copy(phase = RunStartPhase.Started(result.copy(warning = warning), acknowledged = true))
    }

    private fun persistReceipt(receipt: List<String>?, summary: NativeMessage): UiError? =
        runCatching { persist(receipt) }.exceptionOrNull()?.let { failure ->
            UiError(summary.english ?: summary.text(), failure.message?.takeIf(String::isNotBlank) ?: failure.javaClass.simpleName, listOf(summary))
        }

    fun close() {
        closed = true
        if (latest.value?.phase != RunStartPhase.Pending) scope.cancel()
    }
}

private fun restoreRunStart(receipt: List<String>?): RunStartRecord? {
    val entries = receipt ?: return null
    val screenKey = entries.firstOrNull()?.takeIf(String::isNotBlank) ?: return null
    val id = entries.getOrNull(1)?.takeIf(RunIdentity::valid)
    return RunStartRecord(screenKey, if (id == null) RunStartPhase.Unconfirmed()
        else RunStartPhase.Started(RunStartResult(id, null)))
}

private class StartPreflightRejected(val original: Throwable) : Exception(original)

/** Scope this marker to checks that run before calling the native Start bridge. */
internal suspend fun <T> checkRunStartPreflight(block: suspend () -> T): T =
    catchingOperation { block() }.getOrElse { throw StartPreflightRejected(it) }

private suspend fun startAndRecord(
    context: Context, runtime: TrollmRuntime, request: RunStartRequest, screenKey: String,
): RunStartResult = withContext(Dispatchers.IO) {
    val installation = request.sourceInstallation
    val association = checkRunStartPreflight {
        RunTemporaryStorage.sweep(context, request.shareDraftId)
        check(!request.recordToolCalls || request.verifiedInstallation != null)
        check((request.operatorAttempt != null) == (request.operatorRemoteAllowed != null))
        check(request.operatorAttempt == null || request.verifiedInstallation != null)
        check(!SingleFlowStore(context).configured() || request.operatorAttempt != null)
        check(!FrozenReplayLaunch.startInFlight && UnconfirmedForeground.reconcileBeforeStart(runtime)) {
            nativeString(R.string.a_previous_foreground_worker_is_still_unconfirmed, english = "A previous foreground worker is still unconfirmed.")
        }
        check(!runtime.hasActiveRun()) { nativeString(R.string.finish_or_cancel_the_active_run_before, english = "Finish or cancel the active run before starting another.") }
        if (installation != null) runInterruptible {
            MoraySource.authorizeFreshStart(context, JSONObject(checkNotNull(request.sourceAssociation)))
        }
        if (request.declaredSource) {
            SourceInputAdmission.attach(
                checkNotNull(request.sourceAssociation), request.originalInput, request.submittedInput,
            ) { raw, apk -> runtime.admitSourceInput(checkNotNull(installation), raw, apk) }
        } else request.sourceAssociation
    }
    val executionInput = if (request.declaredSource) request.originalInput else request.submittedInput
    val configuration = request.configuration
    val checkModel = request.modelCheck
    val verifiedInstallation = request.verifiedInstallation
    val id = if (verifiedInstallation != null) {
        val protection = checkRunStartPreflight {
            check(installation == null && checkModel == null)
            check(!request.recordToolCalls || request.operatorAttempt == null)
            request.shareDraftId?.let { ShareDraftStore.retain(context, it) }
        }
        protection.use {
            val capture = checkRunStartPreflight {
                if (request.diagnosticLevel == DiagnosticLevel.OFF) null else VerifiedRunCapture(
                    request.diagnosticLevel, DeviceDiagnostics.identity(context), request.diagnosticBudget,
                )
            }
            checkRunStartPreflight {
                val store = SingleFlowStore(context)
                if (request.operatorAttempt != null) {
                    val selection = checkNotNull(store.read())
                    check(selection.attempt == null && selection.runId == null &&
                        selection.flow.sha256 == request.flowSha && selection.installation == verifiedInstallation)
                    check(deviceCredentialReady(context))
                    check(selection.allowRemote == request.operatorRemoteAllowed)
                    store.save(selection.copy(attempt = request.operatorAttempt))
                } else check(!store.configured())
            }
            runtime.startVerifiedAndroidRun(request.flowSha, executionInput, configuration,
                VerifiedAndroidRunOptions(verifiedInstallation, request.shareDraftId, request.operatorAttempt,
                    request.operatorRemoteAllowed, capture, request.recordToolCalls))
        }
    } else if (checkModel != null) {
        val (device, modelConfiguration) = checkRunStartPreflight {
            check(BuildConfig.DIAGNOSTIC)
            DeviceDiagnostics.identity(context) to checkModel.configuration()
        }
        runtime.startHardwareModelCheck(modelConfiguration, checkModel.model.sizeBytes.toULong(), device)
    } else if (request.diagnosticLevel != DiagnosticLevel.OFF) {
        val device = checkRunStartPreflight { DeviceDiagnostics.identity(context) }
        runtime.startDiagnosticRunWithArchiveBudget(request.flowSha, executionInput, configuration,
            request.diagnosticLevel, device, installation, association.takeIf { installation != null },
            request.diagnosticBudget)
    } else if (installation == null) {
        if (configuration == null) runtime.startRun(request.flowSha, request.submittedInput)
        else runtime.startRunConfigured(request.flowSha, request.submittedInput, configuration)
    } else {
        if (configuration == null) runtime.startSourceRun(request.flowSha, installation, executionInput, checkNotNull(association))
        else runtime.startSourceRunConfigured(request.flowSha, installation, executionInput, configuration, checkNotNull(association))
    }
    val storageError = catchingOperation {
        if (request.operatorAttempt != null) {
            val store = SingleFlowStore(context)
            val selection = checkNotNull(store.read())
            check(selection.attempt == request.operatorAttempt &&
                selection.allowRemote == request.operatorRemoteAllowed)
            store.save(selection.copy(runId = id))
        }
        RunHistory(context).record(id, screenKey)
    }.exceptionOrNull()
    val serviceError = catchingOperation { RunService.startNew(context, runtime, id) }.exceptionOrNull()
    RunStartResult(id, combineUiErrors(
        storageError?.let { operationError(UiOperation.SAVE_HISTORY, it) },
        serviceError?.let { operationError(UiOperation.BACKGROUND_PROGRESS, it) },
    ))
}
