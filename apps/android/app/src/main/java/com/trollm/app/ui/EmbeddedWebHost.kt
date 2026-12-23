package com.trollm.app.ui

import android.content.Context
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import com.trollm.app.prepareEmbeddedResource

/** The Compose AndroidView always receives a plain container. WebView provider
 * initialization can fail without preventing the native fallback from rendering. */
internal class EmbeddedWebHost(context: Context) : FrameLayout(context) {
    private var cleanup: (() -> Unit)? = null
    private var released = false

    fun <T : View> mount(create: () -> T, start: (T) -> Unit, close: (T) -> Unit, failed: () -> Unit) {
        val dispose: (T) -> Unit = { view ->
            try { removeView(view) } finally { close(view) }
        }
        val child = prepareEmbeddedResource(create, { view ->
            // Embedded editor and Perfetto keep their own published direction.
            view.layoutDirection = View.LAYOUT_DIRECTION_LTR
            addView(view, LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
            start(view)
        }, dispose, { if (!released) failed() })
        if (child != null) cleanup = { dispose(child) }
    }

    fun release() {
        if (released) return
        released = true
        val action = cleanup
        cleanup = null
        runCatching { action?.invoke() }
    }
}
