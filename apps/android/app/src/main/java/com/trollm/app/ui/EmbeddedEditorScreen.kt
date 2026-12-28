package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebMessage
import android.webkit.WebMessagePort
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import com.trollm.app.EDITOR_HOST
import com.trollm.app.EDITOR_URL
import com.trollm.app.EmbeddedApprovalOwner
import com.trollm.app.EditorAction
import com.trollm.app.EditorMessage
import com.trollm.app.EditorMessages
import com.trollm.app.MAX_EDITOR_ARCHIVE_BYTES
import com.trollm.app.ToolRecordingZip
import com.trollm.app.catchingOperation
import com.trollm.app.configureEmbeddedWebView
import com.trollm.app.deniedEmbeddedRequest
import com.trollm.app.embeddedAsset
import com.trollm.app.localOrigin
import java.util.Base64
import java.util.UUID
import kotlin.coroutines.EmptyCoroutineContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import uniffi.trollm_uniffi.FlowInfo
import uniffi.trollm_uniffi.InstallResult
import uniffi.trollm_uniffi.PersonalBundleReview
import uniffi.trollm_uniffi.TrollmRuntime

private typealias EditorReply = (Boolean, NativeMessage?, JSONObject?) -> Unit
private data class ReviewRequest(val review: PersonalBundleReview, val reply: EditorReply)
private data class ExportRequest(val bytes: ByteArray, val reply: EditorReply)

@Composable
internal fun EmbeddedEditorScreen(
    runtime: TrollmRuntime,
    flowSha: String?,
    installation: String?,
    darkTheme: Boolean,
    onOpen: (FlowInfo, String) -> Unit,
    onBack: () -> Unit,
) {
    val context = LocalContext.current.applicationContext
    val language = LocalConfiguration.current.locales[0].toLanguageTag()
    val scope = rememberCoroutineScope()
    val approvals = remember(runtime) { EmbeddedApprovalOwner { handle ->
        Dispatchers.IO.dispatch(EmptyCoroutineContext, Runnable { catchingOperation { runtime.cancelPersonalBundle(handle) } })
    } }
    var base by remember(flowSha, installation) { mutableStateOf<JSONObject?>(null) }
    var loading by remember(flowSha, installation) { mutableStateOf(flowSha != null) }
    var failure by remember { mutableStateOf<NativeMessage?>(null) }
    var state by remember { mutableStateOf("clean") }
    var confirmClose by rememberSaveable { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var review by remember { mutableStateOf<ReviewRequest?>(null) }
    var export by remember { mutableStateOf<ExportRequest?>(null) }
    var approved by remember { mutableStateOf<InstallResult?>(null) }
    var reviewError by remember { mutableStateOf<NativeMessage?>(null) }
    var saveNotice by remember { mutableStateOf<NativeMessage?>(null) }

    DisposableEffect(approvals) { onDispose { approvals.close() } }
    fun rendererFailed() {
        if (!approvals.active) return
        approvals.close()
        review = null
        busy = false
        failure = nativeMessage(R.string.the_editor_closed_or_could_not_load)
    }
    LaunchedEffect(flowSha, installation) {
        if (flowSha == null) return@LaunchedEffect
        catchingOperation {
            withContext(Dispatchers.IO) {
                val pin = checkNotNull(installation)
                val bytes = runtime.readPersonalBundle(flowSha, pin)
                require(bytes.size in 1..MAX_EDITOR_ARCHIVE_BYTES)
                JSONObject().put("archive", Base64.getEncoder().encodeToString(bytes)).put("installation", pin)
            }
        }.onSuccess { base = it }.onFailure { failure = nativeMessage(R.string.this_exact_revision_could_not_be_reopened) }
        loading = false
    }
    val saver = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/x-tar") }) { uri ->
        val request = export
        export = null
        if (request == null || !approvals.active) {
            if (uri != null) {
                Dispatchers.IO.dispatch(EmptyCoroutineContext, Runnable { ToolRecordingZip.removeIncompleteDestination(context, uri) })
                saveNotice = nativeMessage(R.string.the_bundle_save_could_not_continue_after)
            }
            return@rememberLauncherForActivityResult
        }
        if (uri == null) {
            busy = false
            request.reply(false, nativeMessage(R.string.the_operation_was_cancelled), null)
        } else scope.launch {
            val saved = catchingOperation {
                withContext(Dispatchers.IO) {
                    var complete = false
                    try {
                        checkNotNull(context.contentResolver.openOutputStream(uri, "wt")).use { it.write(request.bytes) }
                        complete = true
                    } finally { if (!complete) ToolRecordingZip.removeIncompleteDestination(context, uri) }
                }
            }
            if (!approvals.active) return@launch
            busy = false
            val error = if (saved.isSuccess) null else nativeMessage(R.string.editor_bundle_save_failed)
            request.reply(saved.isSuccess, error, null)
        }
    }

    fun receive(message: EditorMessage, reply: EditorReply) {
        if (!approvals.active) return
        when (val action = message.action) {
            is EditorAction.DraftState -> {
                state = action.state
                reply(true, null, null)
            }
            is EditorAction.Review -> {
                if (busy || review != null || approved != null) {
                    reply(false, nativeMessage(R.string.editor_finish_review), null)
                    return
                }
                busy = true
                scope.launch {
                    val result = catchingOperation {
                        withContext(Dispatchers.IO + NonCancellable) {
                            check(approvals.active)
                            val candidate = runtime.reviewPersonalBundle(action.bytes, null, action.baseInstallation, null)
                            check(approvals.adopt(candidate.approvalHandle)) { "Editor closed" }
                            candidate
                        }
                    }
                    if (!approvals.active) return@launch
                    busy = false
                    if (result.isSuccess) {
                        reviewError = null
                        review = ReviewRequest(result.getOrThrow(), reply)
                    } else reply(false, nativeMessage(R.string.editor_candidate_unverified), null)
                }
            }
            is EditorAction.Export -> {
                if (busy || review != null) {
                    reply(false, nativeMessage(R.string.editor_finish_review), null)
                    return
                }
                busy = true
                export = ExportRequest(action.bytes, reply)
                catchingOperation { saver.launch("trollm-personal-flow.tar") }.onFailure {
                    export = null
                    busy = false
                    reply(false, nativeMessage(R.string.the_file_picker_could_not_open_try), null)
                }
            }
            EditorAction.OpenInstalled -> {
                val installed = approved
                if (installed == null) {
                    reply(false, nativeMessage(R.string.editor_review_first), null)
                    return
                }
                approved = null
                reply(true, null, null)
                onOpen(FlowInfo(sha256 = installed.flowSha256, id = installed.flowId, version = installed.flowVersion), installed.installationSha256)
            }
        }
    }
    review?.let { request ->
        PersonalCandidateReviewDialog(request.review, busy, reviewError?.text(), onApprove = {
            if (!busy && approvals.active) {
                busy = true
                scope.launch {
                    val result = catchingOperation {
                        withContext(Dispatchers.IO + NonCancellable) {
                            check(approvals.active)
                            val candidate = request.review
                            val installed = runtime.confirmPersonalBundle(candidate.approvalHandle, candidate.pins, null)
                            check(installed.installationSha256 == candidate.pins.installationSha256 &&
                                installed.flowSha256 == candidate.pins.flowSha256 &&
                                installed.archiveSha256 == candidate.pins.archiveSha256)
                            approvals.confirmed(candidate.approvalHandle)
                            installed
                        }
                    }
                    if (!approvals.active) return@launch
                    busy = false
                    result.onSuccess { installed ->
                        approved = installed
                        review = null
                        request.reply(true, null, JSONObject().put("installation", installed.installationSha256))
                    }.onFailure {
                        reviewError = nativeMessage(R.string.the_approval_could_not_be_committed_return)
                    }
                }
            }
        }, onCancel = {
            approvals.cancel()
            review = null
            request.reply(false, nativeMessage(R.string.editor_review_cancelled), null)
        })
    }
    val close = {
        if (!busy && review == null) {
            if (state == "pending" || state == "failed") confirmClose = true else onBack()
        }
    }
    BackHandler { close() }
    if (confirmClose) AlertDialog(
        onDismissRequest = { confirmClose = false },
        title = { Text(nativeString(R.string.leave_the_editor)) },
        text = { Text(nativeString(R.string.some_changes_may_not_have_been_saved)) },
        confirmButton = { TextButton(onClick = onBack) { Text(nativeString(R.string.leave)) } },
        dismissButton = { TextButton(onClick = { confirmClose = false }) { Text(nativeString(R.string.stay)) } },
    )
    Column(Modifier.fillMaxSize().safeDrawingPadding()) {
        Column(Modifier.padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            ScreenHeader(nativeString(R.string.flow_editor), onBack = close)
            Text(nativeString(R.string.drafts_stay_on_this_phone_review_a), style = MaterialTheme.typography.bodySmall)
            Text(nativeString(R.string.models_support_different_languages_try_a_short), style = MaterialTheme.typography.bodySmall)
            saveNotice?.let { Text(it.text(), style = MaterialTheme.typography.bodySmall) }
            approved?.let { installed ->
                SecondaryAction(nativeString(R.string.open_installed_setup), onClick = {
                    approved = null
                    onOpen(FlowInfo(sha256 = installed.flowSha256, id = installed.flowId, version = installed.flowVersion), installed.installationSha256)
                })
            }
        }
        val reason = failure
        when {
            loading -> Text(nativeString(R.string.reading_the_exact_installed_revision), Modifier.padding(16.dp))
            reason != null -> Text(reason.text() + nativeString(R.string.return_to_the_library_and_reopen_the), Modifier.padding(16.dp))
            else -> AndroidView(
                modifier = Modifier.fillMaxWidth().weight(1f),
                factory = { viewContext ->
                    EmbeddedWebHost(viewContext).apply {
                        mount({ EmbeddedEditorView(viewContext, base, darkTheme, language, ::receive, ::rendererFailed) },
                            EmbeddedEditorView::start, EmbeddedEditorView::release, ::rendererFailed)
                    }
                },
                onReset = null,
                onRelease = { it.release() },
                update = { host ->
                    // A settings change must not remount the WebView or lose
                    // an open draft, sample, or outstanding approval.
                    (host.getChildAt(0) as? EmbeddedEditorView)?.updateLanguage(language)
                },
            )
        }
    }
}

private class EmbeddedEditorView(
    context: Context,
    private val base: JSONObject?,
    private val darkTheme: Boolean,
    private var language: String,
    private val receive: (EditorMessage, EditorReply) -> Unit,
    private val failed: () -> Unit,
) : WebView(context) {
    private val session = UUID.randomUUID().toString()
    private val messages = EditorMessages(session)
    private var port: WebMessagePort? = null
    private var gone = false
    @Volatile private var released = false
    private val control = Handler(Looper.getMainLooper())
    private var received = false
    @Volatile private var failureReported = false
    private val active get() = !released && !gone && !failureReported
    private val deadline = Runnable { if (!received) reportFailure() }

    private fun reportFailure() {
        if (released || failureReported) return
        failureReported = true
        val nativePort = port
        port = null
        runCatching { nativePort?.close() }
        failed()
    }

    fun start() {
        configureEmbeddedWebView(this)
        webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse =
                if (released || failureReported) deniedEmbeddedRequest() else embeddedAsset(context, EDITOR_HOST, request)

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
                !request.isForMainFrame || !localOrigin(request.url, EDITOR_HOST) || request.url.encodedPath != "/index.html"

            override fun onPageFinished(view: WebView, url: String) {
                if (active && url == EDITOR_URL && port == null) {
                    if (runCatching { startPort() }.isFailure) reportFailure()
                }
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) reportFailure()
            }

            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                gone = true
                reportFailure()
                return true
            }
        }
        control.postDelayed(deadline, 30_000)
        loadUrl(EDITOR_URL)
    }

    private fun startPort() {
        val pair = createWebMessageChannel()
        try {
            val nativePort = pair[0]
            port = nativePort
            nativePort.setWebMessageCallback(object : WebMessagePort.WebMessageCallback() {
                override fun onMessage(port: WebMessagePort, event: WebMessage) {
                    if (!active || event.ports?.isNotEmpty() == true) return
                    val message = catchingOperation { messages.parse(checkNotNull(event.data)) }.getOrNull()
                    if (message == null) { reportFailure(); return }
                    received = true
                    receive(message) { ok, error, result ->
                        if (active) catchingOperation {
                            val response = messages.reply(message.id, ok, error, result)
                            nativePort.postMessage(WebMessage(response.toString()))
                        }.onFailure { reportFailure() }
                    }
                }
            }, control)
            val init = JSONObject().put("channel", "trollm-editor").put("session", session)
                .put("theme", if (darkTheme) "dark" else "light")
                .put("language", language)
            base?.let { init.put("base", it) }
            postWebMessage(WebMessage(init.toString(), arrayOf(pair[1])), Uri.parse("https://$EDITOR_HOST"))
        } catch (failure: Throwable) {
            pair.forEach { runCatching { it.close() } }
            port = null
            throw failure
        }
    }

    fun updateLanguage(tag: String) {
        if (!active || language == tag) return
        language = tag
        val nativePort = port ?: return // The initial message will use the new tag.
        catchingOperation {
            nativePort.postMessage(WebMessage(messages.language(tag).toString()))
        }.onFailure { reportFailure() }
    }

    fun release() {
        if (released) return
        released = true
        control.removeCallbacks(deadline)
        val nativePort = port
        port = null
        runCatching { nativePort?.close() }
        if (!gone) runCatching { stopLoading() }
        runCatching { destroy() }
    }
}
