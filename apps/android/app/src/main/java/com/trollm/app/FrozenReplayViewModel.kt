package com.trollm.app

import android.app.Application
import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.trollm.app.ui.saveTraceFile
import java.util.UUID
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

internal data class FrozenReplayStart(
    val packJson: String,
    val configurationJson: String,
    val expectedSizeBytes: ULong,
    val includeContent: Boolean,
)

internal sealed interface FrozenReplayLaunchState {
    data object Idle : FrozenReplayLaunchState
    data class Pending(val id: String) : FrozenReplayLaunchState
    data class Started(val runId: String) : FrozenReplayLaunchState
    data class Rejected(val reason: FrozenReplayStartRejection) : FrozenReplayLaunchState
    data object Unconfirmed : FrozenReplayLaunchState
}

private const val FROZEN_DELIVERY_TIMEOUT_MS = 15_000L
private val frozenDeliveryHandler by lazy { Handler(Looper.getMainLooper()) }

internal val FrozenReplayLaunch = FrozenReplayLaunchOwner { expire ->
    frozenDeliveryHandler.postDelayed({ expire() }, FROZEN_DELIVERY_TIMEOUT_MS)
}

internal data class FrozenReplayReconciliation(val id: String, val canRejectAbsent: Boolean)

/** The app owns delivery and reconciliation of one ticket. A claimed ticket
 * stays in flight even when its startup result has become uncertain. */
internal class FrozenReplayLaunchOwner(private val scheduleExpiry: (() -> Unit) -> Unit) {
    private val handoff = FrozenReplayHandoff<FrozenReplayStart>()
    private val mutableState = MutableStateFlow<FrozenReplayLaunchState>(FrozenReplayLaunchState.Idle)
    val state = mutableState.asStateFlow()
    private var configured = false
    private var pendingId: String? = null
    private var claimedId: String? = null
    private var persist: (String?) -> Boolean = { true }

    @get:Synchronized
    val startInFlight: Boolean get() = pendingId != null || claimedId != null

    @get:Synchronized
    val needsReconciliation: Boolean get() = pendingId != null &&
        mutableState.value == FrozenReplayLaunchState.Unconfirmed

    @Synchronized
    fun initialize(restoredId: String?, persistId: (String?) -> Boolean) {
        if (configured) return
        configured = true
        persist = persistId
        pendingId = restoredId?.takeIf(RunIdentity::valid)
        if (pendingId != null) mutableState.value = FrozenReplayLaunchState.Unconfirmed
    }

    @Synchronized
    fun enqueue(id: String, request: FrozenReplayStart): Boolean {
        if (startInFlight) return false
        if (!runCatching { persist(id) }.getOrDefault(false)) {
            mutableState.value = FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.LOCAL_STORAGE)
            return false
        }
        check(handoff.enqueue(id, request))
        pendingId = id
        mutableState.value = FrozenReplayLaunchState.Pending(id)
        scheduleExpiry {
            rejectUndelivered(id)
            markUnconfirmed(id)
        }
        return true
    }

    @Synchronized
    fun take(id: String): FrozenReplayStart? = handoff.take(id)?.also { claimedId = id }

    @Synchronized
    fun rejectUndelivered(id: String) {
        if (handoff.take(id) != null) {
            finish(id, FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.SERVICE_DELIVERY))
        }
    }

    @Synchronized
    fun markUnconfirmed(id: String) {
        if (pendingId == id && claimedId == id) mutableState.value = FrozenReplayLaunchState.Unconfirmed
    }

    @Synchronized
    fun finish(id: String, outcome: FrozenReplayLaunchState) {
        if (claimedId == id) claimedId = null
        if (pendingId != id) return
        val resolved = if (outcome is FrozenReplayLaunchState.Started && outcome.runId != id) {
            FrozenReplayLaunchState.Unconfirmed
        } else outcome
        if (resolved != FrozenReplayLaunchState.Unconfirmed) {
            pendingId = null
            runCatching { persist(null) }
        }
        mutableState.value = resolved
    }

    @Synchronized
    fun reconciliation(): FrozenReplayReconciliation? = pendingId
        ?.takeIf { needsReconciliation }
        ?.let { FrozenReplayReconciliation(it, claimedId == null) }

    @Synchronized
    fun reconcile(read: FrozenReplayReconciliation, savedIds: List<String>) {
        val id = pendingId?.takeIf { it == read.id } ?: return
        if (id in savedIds) {
            pendingId = null
            runCatching { persist(null) }
            mutableState.value = FrozenReplayLaunchState.Started(id)
        } else if (read.canRejectAbsent && claimedId == null && needsReconciliation) {
            finish(id, FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.START_NOT_RETAINED))
        }
    }
}

internal data class FrozenReplaySaved(
    val id: String,
    val status: FrozenReplayStatus?,
    val stale: Boolean = false,
)

internal data class FrozenReplayUi(
    val selection: ModelCheckSelection? = null,
    val capturedEventSeq: ULong? = null,
    val draft: FrozenReplayDraft? = null,
    val busy: Boolean = false,
    val readingHistory: Boolean = true,
    val historyUnavailable: Boolean = false,
    val saved: List<FrozenReplaySaved> = emptyList(),
    val export: FrozenReplayExport? = null,
    val exportPending: Boolean = false,
    val message: NativeMessage? = null,
) {
    val startAvailable: Boolean get() = !busy && saved.none { it.status?.workerActive == true }
}

internal class FrozenReplayViewModel(private val application: Application) : AndroidViewModel(application) {
    private val runtime get() = RuntimeHolder.get(application)
    private val mutableUi = MutableStateFlow(FrozenReplayUi())
    val ui = mutableUi.asStateFlow()
    private var pageGeneration = 0L
    private var historyRevision = 0L
    private val historyReads = Mutex()

    init {
        val receipt = application.getSharedPreferences("frozen-replay-start", Context.MODE_PRIVATE)
        FrozenReplayLaunch.initialize(receipt.getString("id", null)) { id ->
            val update = receipt.edit()
            (if (id == null) update.remove("id") else update.putString("id", id)).commit()
        }
        if (FrozenReplayLaunch.needsReconciliation) viewModelScope.launch { refresh() }
    }

    fun open(selection: ModelCheckSelection?) {
        pageGeneration++
        mutableUi.update {
            it.copy(
                selection = selection, capturedEventSeq = null, draft = null, busy = false,
                export = null, exportPending = false, message = null,
            )
        }
    }

    fun openCaptured(runId: String, eventSeq: ULong) {
        open(null)
        mutableUi.update { it.copy(capturedEventSeq = eventSeq) }
        perform(nativeMessage(R.string.this_saved_prompt_could_not_be_prepared)) {
            val prepared = runtime.prepareCapturedReplay(runId, eventSeq)
            val preview = FrozenReplayPreview.parse(runtime.previewFrozenReplay(prepared.packJson))
            val draft = FrozenReplayDraft(
                prepared.packJson, preview,
                capturedModel = CapturedReplayModel(prepared.configurationJson, prepared.expectedSizeBytes),
            )
            return@perform { current -> current.copy(draft = draft) }
        }
    }

    fun clearPack() {
        mutableUi.update { it.copy(draft = null, message = null) }
    }

    fun importPack(uri: Uri) {
        val selection = mutableUi.value.selection ?: return
        perform(nativeMessage(R.string.choose_a_valid_saved_prompt_file_json)) {
            require(uri.scheme == ContentResolver.SCHEME_CONTENT)
            val json = checkNotNull(application.contentResolver.openInputStream(uri)).use(::readFrozenPack)
            val preview = FrozenReplayPreview.parse(runtime.previewFrozenReplay(json))
            if (preview.matches(selection.model.sha256, selection.model.engine.wireValue)) {
                { current: FrozenReplayUi -> current.copy(draft = FrozenReplayDraft(json, preview)) }
            } else {
                { current: FrozenReplayUi ->
                    current.copy(message = nativeMessage(R.string.this_file_uses_a_different_model_select))
                }
            }
        }
    }

    fun includeReplies(include: Boolean) {
        mutableUi.update { it.copy(draft = it.draft?.copy(includeContent = include)) }
    }

    fun start(): Boolean {
        val current = mutableUi.value
        val draft = current.draft ?: return false
        if (!current.startAvailable || FrozenReplayLaunch.startInFlight) return false
        val id = UUID.randomUUID().toString()
        val request = catchingOperation {
            val model = draft.capturedModel ?: checkNotNull(current.selection).let {
                CapturedReplayModel(it.configuration(), it.model.sizeBytes.toULong())
            }
            FrozenReplayStart(draft.json, model.configurationJson, model.expectedSizeBytes, draft.includeContent)
        }.getOrNull()
        if (request == null) {
            mutableUi.update { it.copy(message = nativeMessage(R.string.check_the_verified_model_and_try_again)) }
            return false
        }
        if (!FrozenReplayLaunch.enqueue(id, request)) return false
        val submitted = catchingOperation { RunService.startFrozenReplay(application, id) }.isSuccess
        if (!submitted) {
            FrozenReplayLaunch.rejectUndelivered(id)
            return false
        }
        clearPack()
        return true
    }

    suspend fun refresh(discover: Boolean = true): Boolean = historyReads.withLock {
        val revision = historyRevision
        val previous = mutableUi.value
        val reconciliation = FrozenReplayLaunch.reconciliation()
        val discoverSaved = discover || previous.readingHistory || previous.historyUnavailable || reconciliation != null
        if (!discoverSaved && previous.saved.all { !it.stale && it.status?.canInspect == true }) {
            return@withLock true
        }
        val refreshed = catchingOperation {
            withContext(Dispatchers.IO) {
                val known = previous.saved.associateBy { it.id }
                val ids = if (discoverSaved) {
                    runtime.listFrozenReplays().filter(RunIdentity::valid).distinct()
                } else {
                    previous.saved.map { it.id }
                }
                ids to ids.map { id ->
                    val old = known[id] ?: FrozenReplaySaved(id, null)
                    if (!discoverSaved && !old.stale && old.status?.canInspect == true) old
                    else old.afterRead(catchingOperation { readStatus(id) })
                }
            }
        }
        if (revision != historyRevision) return@withLock true
        refreshed.onSuccess { (ids, _) ->
            if (reconciliation != null) FrozenReplayLaunch.reconcile(reconciliation, ids)
        }
        mutableUi.update { current ->
            refreshed.fold(
                { (_, saved) -> current.copy(saved = saved, readingHistory = false, historyUnavailable = false) },
                {
                    current.copy(
                        saved = current.saved.map { entry -> entry.copy(stale = true) },
                        readingHistory = false,
                        historyUnavailable = true,
                    )
                },
            )
        }
        refreshed.isSuccess && mutableUi.value.saved.none { it.stale }
    }

    fun cancel(id: String) = perform(nativeMessage(R.string.cancellation_could_not_be_confirmed_check_the)) {
        check(readStatus(id).canCancel)
        runtime.cancelFrozenReplay(id)
        return@perform { it -> it.copy(message = nativeMessage(R.string.cancellation_requested)) }
    }

    fun delete(id: String) = perform(nativeMessage(R.string.the_rerun_could_not_be_deleted), historyChanged = true) {
        runtime.deleteFrozenReplay(id)
        return@perform { current ->
            current.copy(
                saved = current.saved.filterNot { it.id == id },
                export = current.export?.takeUnless { it.runId == id },
                message = nativeMessage(R.string.rerun_deleted_from_this_device),
            )
        }
    }

    fun review(id: String, includeContent: Boolean) = perform(nativeMessage(R.string.the_rerun_report_could_not_be_opened)) {
        val status = readStatus(id)
        check(status.canInspect && (!includeContent || status.contentCaptured))
        val export = FrozenReplayExport.parse(id, includeContent, runtime.frozenReplayReport(id, includeContent))
        return@perform { current -> current.copy(export = export) }
    }

    fun closeReview() {
        mutableUi.update { it.copy(export = null, exportPending = false) }
    }

    fun prepareSave(): String? {
        val current = mutableUi.value
        val report = current.export ?: return null
        if (current.busy || current.exportPending) return null
        mutableUi.update { it.copy(exportPending = true) }
        val suffix = if (report.includeContent) "with-replies" else "receipts"
        return "trollm-frozen-${report.runId}-$suffix.json"
    }

    fun save(uri: Uri?) {
        val report = mutableUi.value.takeIf { it.exportPending }?.export ?: return
        mutableUi.update { it.copy(exportPending = false) }
        if (uri == null) return
        perform(nativeMessage(R.string.the_rerun_report_could_not_be_saved)) {
            require(uri.scheme == ContentResolver.SCHEME_CONTENT)
            checkNotNull(application.contentResolver.openOutputStream(uri, "wt")).use(report::writeTo)
            return@perform { current -> current.copy(message = nativeMessage(R.string.rerun_report_saved)) }
        }
    }

    fun timelineSummary(id: String): String = runtime.frozenTimelineSummary(id)

    fun openPerfetto(id: String) = runtime.openFrozenPerfetto(id)

    fun savePerfetto(id: String, uri: Uri) = perform(nativeMessage(R.string.the_perfetto_trace_could_not_be_saved)) {
        require(uri.scheme == ContentResolver.SCHEME_CONTENT)
        saveTraceFile(application, uri) { runtime.openFrozenPerfetto(id) }
        return@perform { current -> current.copy(message = nativeMessage(R.string.perfetto_trace_saved)) }
    }

    private fun readStatus(id: String): FrozenReplayStatus =
        FrozenReplayStatus.parse(id, runtime.frozenReplayStatus(id))

    private fun perform(
        failure: NativeMessage,
        historyChanged: Boolean = false,
        effect: () -> (FrozenReplayUi) -> FrozenReplayUi,
    ) {
        if (mutableUi.value.busy || mutableUi.value.exportPending) return
        val generation = pageGeneration
        mutableUi.update { it.copy(busy = true, message = null) }
        viewModelScope.launch {
            val result = catchingOperation { withContext(Dispatchers.IO) { effect() } }
            if (historyChanged && result.isSuccess) historyRevision++
            if (generation == pageGeneration) {
                val previous = mutableUi.value
                val updated = result.fold({ it(previous) }, { previous.copy(message = failure) })
                mutableUi.value = updated.copy(busy = false)
            }
            refresh(discover = historyChanged && result.isSuccess)
        }
    }
}

internal fun FrozenReplaySaved.afterRead(result: Result<FrozenReplayStatus>): FrozenReplaySaved =
    result.fold({ copy(status = it, stale = false) }, { copy(stale = true) })
