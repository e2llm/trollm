package com.trollm.app

import android.app.Application
import android.content.ContentResolver
import android.net.Uri
import android.os.Handler
import android.os.Looper
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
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

/** Until the service takes the ticket, its expiry belongs to the app process. */
internal class FrozenReplayLaunchOwner(private val scheduleExpiry: (() -> Unit) -> Unit) {
    private val handoff = FrozenReplayHandoff<FrozenReplayStart>()
    private val mutableState = MutableStateFlow<FrozenReplayLaunchState>(FrozenReplayLaunchState.Idle)
    val state = mutableState.asStateFlow()

    @Synchronized
    fun enqueue(id: String, request: FrozenReplayStart): Boolean {
        if (mutableState.value is FrozenReplayLaunchState.Pending || !handoff.enqueue(id, request)) return false
        mutableState.value = FrozenReplayLaunchState.Pending(id)
        scheduleExpiry { rejectUndelivered(id) }
        return true
    }

    @Synchronized
    fun take(id: String): FrozenReplayStart? = handoff.take(id)

    @Synchronized
    fun rejectUndelivered(id: String) {
        if (handoff.take(id) != null) {
            finish(id, FrozenReplayLaunchState.Rejected(FrozenReplayStartRejection.SERVICE_DELIVERY))
        }
    }

    @Synchronized
    fun finish(id: String, outcome: FrozenReplayLaunchState) {
        if (mutableState.value == FrozenReplayLaunchState.Pending(id)) mutableState.value = outcome
    }
}

internal data class FrozenReplaySaved(
    val id: String,
    val status: FrozenReplayStatus?,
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
    val message: String? = null,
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
        perform("This saved prompt could not be prepared. Check that the original model is still available.") {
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
        perform("Choose a valid saved prompt file (JSON, up to 1 MiB).") {
            require(uri.scheme == ContentResolver.SCHEME_CONTENT)
            val json = checkNotNull(application.contentResolver.openInputStream(uri)).use(::readFrozenPack)
            val preview = FrozenReplayPreview.parse(runtime.previewFrozenReplay(json))
            if (preview.matches(selection.model.sha256, selection.model.engine.wireValue)) {
                { current: FrozenReplayUi -> current.copy(draft = FrozenReplayDraft(json, preview)) }
            } else {
                { current: FrozenReplayUi ->
                    current.copy(message = "This file uses a different model. Select the matching model in Setup.")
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
        if (!current.startAvailable) return false
        val id = UUID.randomUUID().toString()
        val request = catchingOperation {
            val model = draft.capturedModel ?: checkNotNull(current.selection).let {
                CapturedReplayModel(it.configuration(), it.model.sizeBytes.toULong())
            }
            FrozenReplayStart(draft.json, model.configurationJson, model.expectedSizeBytes, draft.includeContent)
        }.getOrNull()
        if (request == null) {
            mutableUi.update { it.copy(message = "Check the verified model and try again.") }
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

    suspend fun refresh(discover: Boolean = true) = historyReads.withLock {
        val revision = historyRevision
        val previous = mutableUi.value
        val discoverSaved = discover || previous.readingHistory || previous.historyUnavailable
        if (!discoverSaved && previous.saved.all { it.status?.canInspect == true }) return@withLock
        val refreshed = catchingOperation {
            withContext(Dispatchers.IO) {
                fun readEntry(id: String) = FrozenReplaySaved(id, catchingOperation { readStatus(id) }.getOrNull())
                if (discoverSaved) {
                    runtime.listFrozenReplays().filter(RunIdentity::valid).distinct().map(::readEntry)
                } else {
                    previous.saved.map { entry ->
                        if (entry.status?.canInspect == true) entry else readEntry(entry.id)
                    }
                }
            }
        }
        if (revision != historyRevision) return@withLock
        mutableUi.update { current ->
            refreshed.fold(
                { saved -> current.copy(saved = saved, readingHistory = false, historyUnavailable = false) },
                {
                    current.copy(
                        saved = current.saved.map { entry -> entry.copy(status = null) },
                        readingHistory = false,
                        historyUnavailable = true,
                    )
                },
            )
        }
    }

    fun cancel(id: String) = perform("Cancellation could not be confirmed. Check the rerun status.") {
        check(readStatus(id).canCancel)
        runtime.cancelFrozenReplay(id)
        return@perform { it -> it.copy(message = "Cancellation requested.") }
    }

    fun delete(id: String) = perform("The rerun could not be deleted.") {
        runtime.deleteFrozenReplay(id)
        return@perform { current ->
            historyRevision++
            current.copy(
                saved = current.saved.filterNot { it.id == id },
                export = current.export?.takeUnless { it.runId == id },
                message = "Rerun deleted from this device.",
            )
        }
    }

    fun review(id: String, includeContent: Boolean) = perform("The rerun report could not be opened.") {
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
        perform("The rerun report could not be saved.") {
            require(uri.scheme == ContentResolver.SCHEME_CONTENT)
            checkNotNull(application.contentResolver.openOutputStream(uri, "wt")).use { it.write(report.bytes) }
            return@perform { current -> current.copy(message = "Rerun report saved.") }
        }
    }

    private fun readStatus(id: String): FrozenReplayStatus =
        FrozenReplayStatus.parse(id, runtime.frozenReplayStatus(id))

    private fun perform(failure: String, effect: () -> (FrozenReplayUi) -> FrozenReplayUi) {
        if (mutableUi.value.busy || mutableUi.value.exportPending) return
        val generation = pageGeneration
        mutableUi.update { it.copy(busy = true, message = null) }
        viewModelScope.launch {
            val result = catchingOperation { withContext(Dispatchers.IO) { effect() } }
            if (generation == pageGeneration) mutableUi.update { previous ->
                val updated = result.fold({ it(previous) }, { previous.copy(message = failure) })
                updated.copy(busy = false)
            }
            refresh(discover = false)
        }
    }
}
