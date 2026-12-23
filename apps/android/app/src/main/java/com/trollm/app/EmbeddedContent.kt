package com.trollm.app

import android.content.Context
import android.net.Uri
import android.view.View
import android.webkit.CookieManager
import android.webkit.ServiceWorkerClient
import android.webkit.ServiceWorkerController
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import java.io.ByteArrayInputStream
import java.io.InputStream

internal const val EDITOR_HOST = "editor.trollm.invalid"
internal const val TRACE_HOST = "trace.trollm.invalid"
internal const val EDITOR_URL = "https://$EDITOR_HOST/index.html"
internal const val TRACE_URL = "https://$TRACE_HOST/shell/index.html"

// Android's ranchu emulator can clip one triangle of every WebGL rectangle
// in the embedded timeline. Send only a local renderer choice to the shell.
internal fun traceViewerUrl(hardware: String): String =
    if (hardware == "ranchu") "$TRACE_URL#canvas2d" else TRACE_URL

/** Only this app's immutable, packaged assets. No path in an incoming URL is a filesystem path. */
internal object EmbeddedRoutes {
    private val pathPattern = Regex("/(?:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/)*[a-zA-Z0-9_.-]*")
    fun asset(host: String, path: String): String? {
        if (!pathPattern.matches(path) || ".." in path || path.endsWith("offline.js") ||
            "service_worker" in path) return null
        val file = if (path.endsWith('/')) path + "index.html" else path
        return when (host) {
            EDITOR_HOST -> when {
                file == "/index.html" || file == "/third-party-notices.txt" ||
                    file.startsWith("/assets/") || file.startsWith("/editor/") -> "embedded/editor$file"
                else -> null
            }
            TRACE_HOST -> when {
                file.startsWith("/perfetto/") -> "embedded$file"
                file == "/shell/index.html" || file == "/shell/host.js" || file == "/shell/host.css" ->
                    "embedded/trace-shell/" + file.substringAfterLast('/')
                else -> null
            }
            else -> null
        }
    }

    fun contentType(file: String): String = when (file.substringAfterLast('.').lowercase()) {
        "html" -> "text/html"
        "js", "mjs" -> "text/javascript"
        "css" -> "text/css"
        "json", "webmanifest" -> "application/json"
        "wasm" -> "application/wasm"
        "woff" -> "font/woff"
        "woff2" -> "font/woff2"
        "ttf" -> "font/ttf"
        "webp" -> "image/webp"
        "svg" -> "image/svg+xml"
        "png" -> "image/png"
        "jpg", "jpeg" -> "image/jpeg"
        "ico" -> "image/x-icon"
        "txt", "sql", "md" -> "text/plain"
        "tar" -> "application/x-tar"
        else -> "application/octet-stream"
    }
}

internal fun localOrigin(uri: Uri, host: String): Boolean =
    uri.scheme == "https" && uri.encodedAuthority == host && uri.encodedPath != null

internal fun deniedEmbeddedRequest(): WebResourceResponse = WebResourceResponse(
    "text/plain", "UTF-8", 403, "Forbidden", mapOf("Cache-Control" to "no-store"),
    ByteArrayInputStream(ByteArray(0)),
)

internal fun embeddedResponse(type: String, input: InputStream, policy: String? = null): WebResourceResponse {
    val headers = mutableMapOf("Cache-Control" to "no-store", "X-Content-Type-Options" to "nosniff",
        "Referrer-Policy" to "no-referrer")
    policy?.let { headers["Content-Security-Policy"] = it }
    return WebResourceResponse(type, if (type.startsWith("text/")) "UTF-8" else null,
        200, "OK", headers, input)
}

internal fun embeddedAsset(context: Context, host: String, request: WebResourceRequest): WebResourceResponse {
    val uri = request.url
    if (request.method != "GET" || !localOrigin(uri, host)) return deniedEmbeddedRequest()
    val asset = EmbeddedRoutes.asset(host, uri.encodedPath.orEmpty()) ?: return deniedEmbeddedRequest()
    val mime = EmbeddedRoutes.contentType(asset)
    val policy = if (mime == "text/html") {
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; " +
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' blob:; " +
            "object-src 'none'; base-uri 'none'; form-action 'none'; frame-src " +
            if (host == EDITOR_HOST) "'none'" else "'self'"
    } else null
    return try { embeddedResponse(mime, context.assets.open(asset), policy) }
    catch (_: Exception) { deniedEmbeddedRequest() }
}

internal fun configureEmbeddedWebView(view: WebView) {
    view.isSaveEnabled = false
    view.importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS
    view.settings.apply {
        javaScriptEnabled = true
        domStorageEnabled = true
        allowFileAccess = false
        allowContentAccess = false
        blockNetworkLoads = true
        cacheMode = WebSettings.LOAD_NO_CACHE
        mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        javaScriptCanOpenWindowsAutomatically = false
        setSupportMultipleWindows(false)
        setGeolocationEnabled(false)
        mediaPlaybackRequiresUserGesture = true
    }
    CookieManager.getInstance().setAcceptCookie(false)
    CookieManager.getInstance().setAcceptThirdPartyCookies(view, false)
    ServiceWorkerController.getInstance().apply {
        serviceWorkerWebSettings.apply {
            blockNetworkLoads = true
            allowFileAccess = false
            allowContentAccess = false
            cacheMode = WebSettings.LOAD_NO_CACHE
        }
        setServiceWorkerClient(object : ServiceWorkerClient() {
            override fun shouldInterceptRequest(request: WebResourceRequest) = deniedEmbeddedRequest()
        })
    }
    // WebChromeClient never forwards the console, permissions, file choosers or popups.
    view.webChromeClient = object : WebChromeClient() {
        override fun onConsoleMessage(consoleMessage: android.webkit.ConsoleMessage?): Boolean = true
    }
    view.setDownloadListener { _, _, _, _, _ -> }
}
