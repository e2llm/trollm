package com.trollm.app.ui

import androidx.annotation.DrawableRes
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import com.trollm.app.BundledStarter
import com.trollm.app.R

@Composable
internal fun BoardGlyph(
    @DrawableRes icon: Int,
    modifier: Modifier = Modifier.size(20.dp),
    tint: Color = LocalContentColor.current,
) {
    // Each glyph accompanies a text label or a parent with an accessible action.
    Icon(painterResource(icon), contentDescription = null, modifier = modifier, tint = tint)
}

@Composable
internal fun ModuleIcon(@DrawableRes icon: Int) {
    Surface(shape = MaterialTheme.shapes.small, color = MaterialTheme.colorScheme.primaryContainer) {
        Box(Modifier.size(32.dp), contentAlignment = Alignment.Center) {
            BoardGlyph(icon, tint = MaterialTheme.colorScheme.onPrimaryContainer)
        }
    }
}

@DrawableRes
internal fun flowGlyph(starter: BundledStarter?): Int = when (starter) {
    BundledStarter.TEXT_SUMMARY -> R.drawable.ic_flow_text
    BundledStarter.CHECK_TOTAL -> R.drawable.ic_flow_calc
    BundledStarter.BROWSER_SUMMARY -> R.drawable.ic_flow_browser
    null -> R.drawable.ic_flow_graph
}

/** Silkscreen on the featured card. It stays behind the portrait and outside text margins. */
internal fun Modifier.boardTraces() = drawWithCache {
    val unit = 1.dp.toPx()
    val right = size.width
    val rtl = layoutDirection == LayoutDirection.Rtl
    fun fromEnd(dp: Int) = if (rtl) dp * unit else right - dp * unit
    val traceColor = Color(0xFF684852)
    val trace = Path().apply {
        for (lane in 0..2) {
            val top = fromEnd(108 - lane * 9)
            val pad = fromEnd(85 - lane * 9)
            moveTo(top, 0f)
            lineTo(top, 19 * unit)
            lineTo(pad, 42 * unit)
            lineTo(pad, 54 * unit)
        }
    }
    onDrawBehind {
        drawPath(trace, traceColor, style = Stroke(width = unit))
        for (lane in 0..2) {
            drawCircle(traceColor, 2.6f * unit, Offset(fromEnd(85 - lane * 9), 56 * unit), style = Stroke(unit))
        }
        // Edge-connector fingers are deliberately painted at the outside edge.
        for (finger in 0..5) {
            val x = fromEnd(28 + finger * 7)
            drawLine(Color(0xFFB68D6B), Offset(x, size.height - 3 * unit), Offset(x, size.height), 3 * unit)
        }
    }
}
