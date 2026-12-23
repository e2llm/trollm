package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

import android.os.Build
import android.os.Handler
import android.os.Looper
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.trollm.app.TRACE_HOST
import com.trollm.app.TraceChunkSource
import com.trollm.app.TraceViewerInput
import com.trollm.app.configureEmbeddedWebView
import com.trollm.app.deniedEmbeddedRequest
import com.trollm.app.embeddedAsset
import com.trollm.app.embeddedResponse
import com.trollm.app.localOrigin
import com.trollm.app.traceViewerUrl
import java.io.ByteArrayInputStream
import uniffi.trollm_uniffi.PerfettoExport

@Composable
internal fun PerfettoViewerButton(id: String, enabled: Boolean, coverage: String?, open: () -> PerfettoExport) {
    var opened by rememberSaveable(id) { mutableStateOf(false) }
    SecondaryAction(nativeString(R.string.view_in_perfetto), enabled = enabled, onClick = { opened = true })
    if (!opened || !enabled) return
    var failure by remember(id) { mutableStateOf<NativeMessage?>(null) }
    Dialog(onDismissRequest = { opened = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.safeDrawingPadding()) {
                Column(Modifier.padding(horizontal = 12.dp)) {
                    ScreenHeader(title = "Perfetto", onBack = { opened = false })
                    coverage?.let { Text(it, Modifier.padding(bottom = 4.dp)) }
                }
                val error = failure
                if (error != null) {
                    Text(error.text(), Modifier.padding(16.dp))
                    SecondaryAction(nativeString(R.string.back_to_run), onClick = { opened = false })
                } else AndroidView(
                    modifier = Modifier.fillMaxWidth().weight(1f),
                    factory = { context ->
                        val input = TraceViewerInput {
                            val source = open()
                            TraceChunkSource(source::nextChunk) {
                                try { source.cancel() } finally { source.close() }
                            }
                        }
                        fun fail() {
                            runCatching { input.close() }
                            failure = nativeMessage(R.string.perfetto_closed_or_could_not_load_return)
                        }
                        EmbeddedWebHost(context).apply {
                            mount({ EmbeddedTraceView(context, input, ::fail) }, EmbeddedTraceView::start,
                                EmbeddedTraceView::release, ::fail)
                        }
                    },
                    onReset = null,
                    onRelease = { it.release() },
                )
            }
        }
    }
}

private class EmbeddedTraceView(
    context: android.content.Context,
    private val input: TraceViewerInput,
    private val failed: () -> Unit,
) : WebView(context) {
    private val control = Handler(Looper.getMainLooper())
    private var gone = false
    @Volatile private var released = false
    @Volatile private var failureReported = false
    private fun reportFailure() {
        if (released || failureReported) return
        failureReported = true
        runCatching { input.close() }
        failed()
    }
    private val deadline = object : Runnable {
        override fun run() {
            if (input.isFinished || released) return
            if (System.nanoTime() - input.lastProgressNs >= 90_000_000_000L) {
                reportFailure()
            } else control.postDelayed(this, 5_000)
        }
    }

    fun start() {
        configureEmbeddedWebView(this)
        webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse {
                if (released || failureReported) return deniedEmbeddedRequest()
                if (localOrigin(request.url, TRACE_HOST) && !request.isForMainFrame) {
                    if (request.url.encodedPath == "/input" && request.method == "GET") {
                        return try {
                            val stream = input.claim() ?: return deniedEmbeddedRequest()
                            embeddedResponse("application/octet-stream", stream)
                        } catch (_: Exception) { deniedEmbeddedRequest() }
                    }
                    if (request.url.encodedPath == "/cancel" && request.method == "POST") {
                        input.close()
                        return embeddedResponse("text/plain", ByteArrayInputStream(ByteArray(0)))
                    }
                }
                return embeddedAsset(context, TRACE_HOST, request)
            }

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                if (!localOrigin(request.url, TRACE_HOST)) return true
                val path = request.url.encodedPath.orEmpty()
                return if (request.isForMainFrame) path != "/shell/index.html"
                else !path.startsWith("/perfetto/")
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
        control.postDelayed(deadline, 5_000)
        loadUrl(traceViewerUrl(Build.HARDWARE))
    }

    fun release() {
        if (released) return
        released = true
        control.removeCallbacks(deadline)
        runCatching { input.close() }
        if (!gone) runCatching { stopLoading() }
        runCatching { WebStorage.getInstance().deleteOrigin("https://$TRACE_HOST") }
        runCatching { destroy() }
    }
}
