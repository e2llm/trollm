package com.trollm.app

import android.content.ClipData
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import java.io.Closeable
import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import uniffi.trollm_uniffi.FlowInfo
import uniffi.trollm_uniffi.TrollmRuntime

internal sealed interface IncomingShare {
    data class Text(val mime: String, val value: String) : IncomingShare
    data class Files(val items: List<SharedUri>) : IncomingShare
}

internal data class SharedUri(val uri: Uri, val mime: String)

internal data class ShareTarget(
    val flow: FlowInfo,
    val setup: FlowSetup,
    val mapping: ShareReceive,
    val text: String? = null,
    val installation: String? = null,
    val usesRemote: Boolean = false,
) {
    val readsNote: Boolean get() = mapping.interpretation == ShareInterpretation.TEXT && text == null

    // Match the installed revision shown by the library and the export.
    // An older target may only identify its root plan.
    fun revisionPrefix(duplicateTitle: Boolean): String? =
        (installation ?: flow.sha256.takeIf { duplicateTitle })?.take(12)
}

internal fun FlowSetup.matchShare(flow: FlowInfo, incoming: IncomingShare): ShareTarget? =
    sharing?.receive?.firstNotNullOfOrNull { mapping ->
        when (incoming) {
            is IncomingShare.Text -> mapping.textValue(incoming.mime, incoming.value, inputFields)
                ?.let { ShareTarget(flow, this, mapping, it) }
            is IncomingShare.Files -> if (
                mapping.interpretation == ShareInterpretation.ATTACHMENT &&
                incoming.items.size in 1..mapping.maxItems && incoming.items.all { mapping.acceptsAttachment(it.mime) }
            ) ShareTarget(flow, this, mapping) else null
        }
    }

/** Keep inline text, text file and opaque attachment admission distinct. */
internal fun FlowSetup.shareOptions(flow: FlowInfo, share: IncomingShare): List<ShareTarget> = buildList {
    if (share is IncomingShare.Files && share.items.singleOrNull()?.mime == "text/plain" &&
        inputFields.none { it.kind == "attachment" && it.required }) {
        noteMapping()?.let { add(ShareTarget(flow, this@shareOptions, it)) }
    }
    matchShare(flow, share)?.let { add(it) }
}

/** Capture the destination before leaving the activity. Never retain the URI or an editor here. */
internal class NotePicker {
    private var destination: Pair<String, ShareTarget>? = null

    fun begin(screen: String, target: ShareTarget) {
        require(target.readsNote && target.installation != null)
        destination = screen to target
    }

    fun finish(screen: String): ShareTarget? {
        val request = destination?.takeIf { it.first == screen } ?: return null
        destination = null
        return request.second
    }
}

internal sealed interface NoteSlot {
    data object Waiting : NoteSlot
    data object Unavailable : NoteSlot

    companion object {
        fun forDraft(
            target: ShareTarget?,
            editable: Boolean,
            setupFinished: Boolean,
            replace: (String, String) -> Unit,
        ): NoteSlot = when {
            !editable -> Unavailable
            target != null -> NoteEditor(target) { value -> replace(target.mapping.input, value) }
            setupFinished -> Unavailable
            else -> Waiting
        }
    }
}

// A started run retains the draft's key. Only an open, installed setup can accept edits.
internal val AppNavigation.noteDraftKey: String?
    get() = runScreenKey?.takeIf {
        page == AppPage.FLOW && flow != null && runId == null && sourceInstallation == null
    }

/** Restore a retained draft before showing the modal preview so its editor can reattach. */
internal fun AppNavigation.noteDraftFor(flowSha: String): AppNavigation? {
    val draft = if (returnToFlow && (page == AppPage.CONNECTIONS || page == AppPage.FROZEN_REPLAY)) back() else this
    return draft.takeIf { it.noteDraftKey != null && it.flow?.sha256 == flowSha }
}

internal enum class NoteDelivery { NEW, REPLACE, WAIT, CHANGED }

/** Held only while the matching editable run screen is composed. */
internal class NoteEditor(val target: ShareTarget, val applyText: (String) -> Unit) : NoteSlot {
    fun matches(other: ShareTarget): Boolean =
        target.flow.sha256 == other.flow.sha256 && target.installation != null &&
            target.installation == other.installation && target.mapping == other.mapping
}

internal class IncomingShareViewModel : ViewModel() {
    val picker = NotePicker()
    private val latest = MutableStateFlow<Notice?>(null)
    val notice = latest.asStateFlow()

    private val staging = MutableStateFlow<Stage?>(null)
    val stage = staging.asStateFlow()
    private var intakeRevision = 0L
    private var intakeJob: Job? = null
    private var stageJob: Job? = null
    private var visibleDraft: Pair<String, Closeable>? = null

    internal class Notice(val share: IncomingShare?)

    internal sealed interface Stage {
        data object Copying : Stage
        data object Reading : Stage
        class NoteFailed(val problem: NoteProblem, val limit: Long) : Stage
        class NotePreview(val target: ShareTarget, val value: String, private val draftScreen: String?) : Stage {
            // Never turn a temporarily detached editor into permission to replace the entire draft.
            fun delivery(visibleScreen: String?, slot: NoteSlot): NoteDelivery = when {
                draftScreen == null -> NoteDelivery.NEW
                draftScreen != visibleScreen -> NoteDelivery.CHANGED
                slot == NoteSlot.Waiting -> NoteDelivery.WAIT
                slot is NoteEditor && slot.matches(target) -> NoteDelivery.REPLACE
                else -> NoteDelivery.CHANGED
            }
        }
        data class Failed(val message: String) : Stage
        data class Ready(val flow: FlowInfo, val staged: ShareDraftStore.Staged) : Stage
    }

    private fun cancelIntake() {
        intakeRevision++
        intakeJob?.cancel()
        intakeJob = null
    }

    fun receive(context: Context, intent: Intent) {
        if (intent.action !in setOf(Intent.ACTION_SEND, Intent.ACTION_SEND_MULTIPLE) || staging.value != null) return
        cancelIntake()
        latest.value = null
        val revision = intakeRevision
        val application = context.applicationContext
        intakeJob = viewModelScope.launch {
            val payload = withContext(Dispatchers.IO) { catchingOperation { decodeShare(application, intent) }.getOrNull() }
            if (revision == intakeRevision && staging.value == null) latest.value = Notice(payload)
        }
    }

    fun chooseNote(context: Context, runtime: TrollmRuntime, uri: Uri, target: ShareTarget, screen: String) {
        if (latest.value != null || staging.value != null) return
        cancelIntake()
        val notice = Notice(IncomingShare.Files(listOf(SharedUri(uri, "text/plain"))))
        latest.value = notice
        stageNote(context, runtime, notice, target, screen)
    }

    fun stageNote(context: Context, runtime: TrollmRuntime, notice: Notice, target: ShareTarget, draftScreen: String?) {
        val source = (notice.share as? IncomingShare.Files)?.items?.singleOrNull() ?: return
        if (latest.value !== notice || staging.value != null || !target.readsNote) return
        staging.value = Stage.Reading
        val application = context.applicationContext
        stageJob = viewModelScope.launch {
            val next = catchingOperation {
                val value = readSelectedNote(application, source.uri, target)
                val installation = withContext(Dispatchers.IO) { runtime.flowInstallationSha256(target.flow.sha256) }
                if (installation != target.installation) throw NoteReadException(NoteProblem.REVISION)
                Stage.NotePreview(target, value, draftScreen)
            }.getOrElse {
                Stage.NoteFailed((it as? NoteReadException)?.problem ?: NoteProblem.ACCESS, target.mapping.maxBytes)
            }
            if (latest.value === notice && staging.value === Stage.Reading) staging.value = next
        }
    }

    fun stageFiles(context: Context, runtime: TrollmRuntime, notice: Notice, target: ShareTarget) {
        val files = notice.share as? IncomingShare.Files ?: return
        if (latest.value !== notice || staging.value != null) return
        staging.value = Stage.Copying
        val application = context.applicationContext
        stageJob = viewModelScope.launch {
            var staged: ShareDraftStore.Staged? = null
            try {
                catchingOperation {
                    runInterruptible(Dispatchers.IO) {
                        val installation = checkNotNull(target.installation)
                        val selected = ShareDraftStore.stage(application, target, files, installation)
                        staged = selected
                        runtime.verifyShareDraft(target.flow.sha256, checkNotNull(selected.draft.filesId),
                            selected.draft.input, selected.draft.value)
                    }
                }.onSuccess {
                    staging.value = Stage.Ready(target.flow, checkNotNull(staged))
                    staged = null
                }.onFailure {
                    staging.value = Stage.Failed("The shared files could not be verified. Check their type and size or share them again.")
                }
            } finally {
                staged?.lease?.close()
            }
        }
    }

    fun openStaged(ready: Stage.Ready): ShareDraft? {
        if (staging.value !== ready) return null
        val draft = ready.staged.draft
        visibleDraft?.second?.close()
        visibleDraft = checkNotNull(draft.filesId) to ready.staged.lease
        staging.value = null
        latest.value = null
        return draft
    }

    fun keepVisibleDraft(context: Context, id: String?) {
        if (visibleDraft?.first == id) return
        visibleDraft?.second?.close()
        visibleDraft = id?.let {
            runCatching { it to ShareDraftStore.retain(context.applicationContext, it) }.getOrNull()
        }
    }

    fun dismiss(notice: Notice) {
        if (latest.value !== notice) return
        stageJob?.cancel()
        stageJob = null
        (staging.value as? Stage.Ready)?.staged?.lease?.close()
        staging.value = null
        latest.value = null
        cancelIntake()
    }

    override fun onCleared() {
        (staging.value as? Stage.Ready)?.staged?.lease?.close()
        visibleDraft?.second?.close()
    }
}

internal fun normalizedMime(value: String?): String? =
    value?.trim()?.lowercase(Locale.ROOT)?.takeIf { ShareMime.transportPattern(it) }

private val sharedFileTypes = ShareTypeLookup(sharedProviderReads)

private suspend fun decodeShare(context: Context, intent: Intent): IncomingShare {
    val mime = requireNotNull(normalizedMime(intent.type))
    val multiple = intent.action == Intent.ACTION_SEND_MULTIPLE
    val clip = intent.clipData
    val maxItems = FlowSharing.MAX_FILE_ITEMS
    require((clip?.itemCount ?: 0) <= maxItems)
    val streamExtras = if (multiple) {
        val list = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java).orEmpty()
        require(list.size <= maxItems)
        require(!intent.hasExtra(Intent.EXTRA_STREAM) || list.isNotEmpty())
        list
    } else listOfNotNull(intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)).also {
        require(!intent.hasExtra(Intent.EXTRA_STREAM) || it.isNotEmpty())
    }
    val clipItems = List(clip?.itemCount ?: 0) { checkNotNull(clip).getItemAt(it) }
    require(clipItems.none { it.intent != null })
    val streams = (streamExtras + clipItems.mapNotNull(ClipData.Item::getUri)).distinct()
    val textUri = mime in setOf("text/plain", "text/uri-list") && streamExtras.isEmpty() &&
        streams.size == 1 && streams.single().scheme in setOf("http", "https")
    if (streams.isNotEmpty() && !textUri) {
        require(streams.size in 1..(if (multiple) maxItems else 1))
        require(intent.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION != 0)
        val items = sharedFileTypes.resolveChecked(streams) { uri, request ->
            requireSharedRead(context, uri, request)
            request.ensureActive()
            val actual = normalizedMime(context.contentResolver.getType(uri))
                ?: "application/octet-stream"
            require(ShareMime.concrete(actual) && ShareMime.matches(mime, actual))
            SharedUri(uri, actual)
        }
        return IncomingShare.Files(requireNotNull(items))
    }
    require(!multiple && mime in setOf("text/plain", "text/uri-list"))
    val extra = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)
    require(!intent.hasExtra(Intent.EXTRA_TEXT) || extra != null)
    val values = (listOfNotNull(extra) + clipItems.mapNotNull { it.text }).map { value ->
        require(value.length <= 48 * 1024)
        value.toString()
    }.distinct()
    val text = if (values.isEmpty()) streams.single().toString() else values.single()
    if (textUri && mime == "text/plain") require(text.trim() == streams.single().toString())
    require(text.isNotBlank() && text.toByteArray(Charsets.UTF_8).size <= 48 * 1024)
    return IncomingShare.Text(mime, text)
}
