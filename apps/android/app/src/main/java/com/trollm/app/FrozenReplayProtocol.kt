package com.trollm.app

import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import org.json.JSONObject
import uniffi.trollm_uniffi.TrollmException

internal const val FROZEN_PACK_LIMIT = 1024 * 1024
internal const val FROZEN_REPORT_LIMIT = 4 * 1024 * 1024

internal fun readFrozenPack(input: InputStream): String {
    val bytes = input.readNBytes(FROZEN_PACK_LIMIT + 1)
    require(bytes.isNotEmpty() && bytes.size <= FROZEN_PACK_LIMIT)
    return Charsets.UTF_8.newDecoder()
        .onMalformedInput(CodingErrorAction.REPORT)
        .onUnmappableCharacter(CodingErrorAction.REPORT)
        .decode(ByteBuffer.wrap(bytes))
        .toString()
}

internal data class FrozenReplayPreview(
    val packSha256: String,
    val modelSha256: String,
    val engine: String,
    val caseCount: Int,
    val contextTokens: Int,
    val temperature: Double,
    val topP: Double,
    val seed: String,
) {
    fun matches(modelSha256: String, engine: String): Boolean =
        this.modelSha256 == modelSha256 && this.engine == engine

    companion object {
        fun parse(json: String): FrozenReplayPreview {
            val doc = JSONObject(json)
            val settings = doc.getJSONObject("settings")
            return FrozenReplayPreview(
                doc.getString("packSha256"),
                doc.getString("modelSha256"),
                doc.getString("engine"),
                doc.getInt("caseCount"),
                settings.getInt("contextTokens"),
                settings.getDouble("temperature"),
                settings.getDouble("topP"),
                settings.get("seed").toString(),
            ).also {
                val digest = Regex("[0-9a-f]{64}")
                require(digest.matches(it.packSha256) && digest.matches(it.modelSha256))
                require(it.caseCount > 0 && it.contextTokens > 0)
                require(it.temperature.isFinite() && it.topP.isFinite() && it.seed.toULongOrNull() != null)
            }
        }
    }
}

internal enum class FrozenReplayState(val wire: String, @androidx.annotation.StringRes private val labelId: Int, private val english: String) {
    RUNNING("running", R.string.running, "Running"),
    SUCCEEDED("succeeded", R.string.completed, "Completed"),
    FAILED("failed", R.string.failed, "Failed"),
    CANCELLED("cancelled", R.string.cancelled, "Cancelled"),
    INTERRUPTED("interrupted", R.string.interrupted, "Interrupted");

    val label: String get() = nativeString(labelId, english = english)
}

internal data class FrozenReplayStatus(
    val state: FrozenReplayState,
    val workerActive: Boolean,
    val planned: Int,
    val completed: Int,
    val contentCaptured: Boolean,
    val capturedSource: Boolean,
    val perfetto: JSONObject? = null,
) {
    val canCancel: Boolean get() = workerActive && state == FrozenReplayState.RUNNING
    val canInspect: Boolean get() = !workerActive && state != FrozenReplayState.RUNNING
    val canExportTrace: Boolean get() = canInspect && (perfetto?.optLong("workers") ?: 0L) > 0L

    companion object {
        fun parse(expectedRunId: String, json: String): FrozenReplayStatus {
            val doc = JSONObject(json)
            require(doc.getString("runId") == expectedRunId)
            return FrozenReplayStatus(
                FrozenReplayState.entries.single { it.wire == doc.getString("state") },
                doc.getBoolean("workerActive"),
                doc.getInt("planned"),
                doc.getInt("completed"),
                doc.getBoolean("contentCaptured"),
                doc.optBoolean("capturedSource"),
                doc.optJSONObject("perfetto"),
            ).also { require(it.planned > 0 && it.completed in 0..it.planned) }
        }
    }
}

internal data class SavedModelCall(
    val eventSeq: ULong,
    val request: JSONObject,
    val response: String?,
    val canRequestReplay: Boolean,
)

internal fun savedModelCalls(report: JSONObject): List<SavedModelCall> {
    val exactContent = report.optJSONObject("contentProvenance")?.optBoolean("exactReplay") == true
    val calls = report.optJSONObject("content")?.optJSONArray("calls") ?: return emptyList()
    val failedSequences = buildSet {
        val receipts = report.optJSONArray("modelCalls") ?: return@buildSet
        for (index in 0 until receipts.length()) {
            val receipt = receipts.optJSONObject(index) ?: continue
            if (receipt.opt("failed") == true && receipt.opt("finishReason") === JSONObject.NULL) {
                receipt.opt("seq")?.toString()?.toULongOrNull()?.let { add(it) }
            }
        }
    }
    return (0 until calls.length()).mapNotNull { index ->
        val call = calls.optJSONObject(index) ?: return@mapNotNull null
        val seq = call.opt("eventSeq")?.toString()?.toULongOrNull()?.takeIf { it > 0uL }
            ?: return@mapNotNull null
        val request = call.optJSONObject("request") ?: return@mapNotNull null
        val retainedReply = call.opt("responseText")
        val failedWithoutReply = retainedReply === JSONObject.NULL && seq in failedSequences
        val canRequestReplay = exactContent && request.has("grammarGbnf") &&
            (retainedReply is String || failedWithoutReply)
        SavedModelCall(seq, request, retainedReply as? String, canRequestReplay)
    }
}

internal data class CapturedReplayModel(val configurationJson: String, val expectedSizeBytes: ULong)

/** Consent and the preview belong only to the current pack. */
internal data class FrozenReplayDraft(
    val json: String,
    val preview: FrozenReplayPreview,
    val includeContent: Boolean = false,
    val capturedModel: CapturedReplayModel? = null,
)

/** A single-use handoff. Only the service that receives this ID can take the draft. */
internal class FrozenReplayHandoff<T> {
    private var pending: Pair<String, T>? = null

    @Synchronized
    fun enqueue(id: String, value: T): Boolean {
        if (pending != null) return false
        pending = id to value
        return true
    }

    @Synchronized
    fun take(id: String): T? {
        val entry = pending?.takeIf { it.first == id } ?: return null
        pending = null
        return entry.second
    }
}

/** Android can deliver a foreground-service start after the process-private ticket is gone. */
internal fun <T : Any> deliverFrozenReplayStart(
    hasForegroundWork: Boolean,
    requestId: String?,
    promote: () -> Unit,
    take: (String) -> T?,
    launch: (String, T) -> Unit,
    stopAttempt: () -> Unit,
) {
    if (!hasForegroundWork) promote()
    val request = requestId?.let(take)
    if (request != null) launch(checkNotNull(requestId), request)
    else if (!hasForegroundWork) stopAttempt()
}

internal class FrozenReplayExport private constructor(
    val runId: String,
    val includeContent: Boolean,
    private val bytes: ByteArray,
    private val json: String,
    private val pageEnds: List<Int>,
    val hardwareSampleCount: Int,
    val capturedSource: Boolean,
    val includesFirmwareBuild: Boolean,
) {
    val byteCount: Int get() = bytes.size
    val pageCount: Int get() = pageEnds.size

    /** Restrict reporting to a chosen reply. The surrounding evidence stays private. */
    val replies: List<String> by lazy {
        if (!includeContent) emptyList() else {
            val cases = JSONObject(json).getJSONArray("cases")
            (0 until cases.length()).mapNotNull { index ->
                (cases.getJSONObject(index).opt("responseText") as? String)?.takeIf { it.isNotBlank() }
            }
        }
    }

    fun page(index: Int): String = json.substring(
        if (index == 0) 0 else pageEnds[index - 1],
        pageEnds[index],
    )

    fun writeTo(output: OutputStream) = output.write(bytes)

    companion object {
        fun parse(runId: String, includeContent: Boolean, json: String): FrozenReplayExport {
            val bytes = json.toByteArray(Charsets.UTF_8)
            check(bytes.size in 1..FROZEN_REPORT_LIMIT)
            val doc = JSONObject(json)
            check(doc.getString("format") == "trollm.frozen-call-results.v1")
            check(doc.getString("runId") == runId && doc.getBoolean("includeContent") == includeContent)
            val cases = doc.getJSONArray("cases")
            if (!includeContent) {
                check((0 until cases.length()).none { cases.getJSONObject(it).has("responseText") })
            }
            val pageEnds = buildList {
                var start = 0
                while (start < json.length) {
                    var end = (start + 12 * 1024).coerceAtMost(json.length)
                    if (end < json.length && json[end - 1].isHighSurrogate() && json[end].isLowSurrogate()) end--
                    add(end)
                    start = end
                }
            }
            return FrozenReplayExport(
                runId, includeContent, bytes, json, pageEnds,
                doc.getJSONArray("deviceSamples").length(),
                doc.optJSONObject("capturedSource") != null,
                doc.optJSONObject("device")?.opt("firmwareBuild").let { it is String && it.isNotBlank() },
            )
        }
    }
}

internal enum class FrozenReplayStartRejection(@androidx.annotation.StringRes private val labelId: Int, private val english: String) {
    SERVICE_DELIVERY(R.string.keep_the_app_open_and_try_again, "Keep the app open and try again."),
    START_NOT_RETAINED(R.string.no_saved_rerun_was_found_for_this, "No saved rerun was found for this start. Check the verified model and try again."),
    PREPARATION(R.string.reopen_the_app_and_try_again, "Reopen the app and try again."),
    ACTIVE_WORKER(R.string.finish_or_cancel_the_current_run_first, "Finish or cancel the current run first."),
    SAVED_SESSIONS_FULL(R.string.delete_a_rerun_before_starting_another, "Delete a rerun before starting another."),
    MODEL_UNAVAILABLE(R.string.check_that_the_required_model_is_installed, "Check that the required model is installed and supported."),
    LOCAL_STORAGE(R.string.check_app_storage_and_the_verified_model, "Check app storage and the verified model before trying again."),
    REPLAY_PREFLIGHT(R.string.check_the_saved_prompt_and_its_model, "Check the saved prompt and its model before trying again.");

    val nextStep: String get() = nativeString(labelId, english = english)
}

internal fun frozenReplayNativeRejection(error: Throwable): FrozenReplayLaunchState {
    // These exact native admission messages are closed choices. Never display the error text.
    val reason = when (error) {
        is TrollmException.Run -> when (error.v1) {
            "frozen replay start ID already exists" -> return FrozenReplayLaunchState.Unconfirmed
            "finish the active worker before starting frozen replay" -> FrozenReplayStartRejection.ACTIVE_WORKER
            "delete a saved frozen replay before starting another" -> FrozenReplayStartRejection.SAVED_SESSIONS_FULL
            else -> FrozenReplayStartRejection.REPLAY_PREFLIGHT
        }
        is TrollmException.Io -> FrozenReplayStartRejection.LOCAL_STORAGE
        is TrollmException.ModelUnavailable -> FrozenReplayStartRejection.MODEL_UNAVAILABLE
        else -> return FrozenReplayLaunchState.Unconfirmed
    }
    return FrozenReplayLaunchState.Rejected(reason)
}
