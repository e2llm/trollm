package com.trollm.app.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import org.junit.Assert.assertTrue
import org.junit.Test

class TrollmContrastTest {
    private fun checkText(label: String, foreground: Color, background: Color) {
        val a = foreground.luminance()
        val b = background.luminance()
        val contrast = (maxOf(a, b) + 0.05f) / (minOf(a, b) + 0.05f)
        assertTrue("$label has contrast $contrast", contrast >= 4.5f)
    }

    @Test
    fun actionsAndReadoutsAreReadableOnBothSystemThemes() {
        checkText("primary button", BoardInk, SignalPink)
        checkText("featured title", BoardLabel, BoardInk)
        checkText("featured metadata", BoardMuted, BoardInk)
        checkText("featured label", LedLime, BoardInk)
        for (dark in listOf(false, true)) {
            val colors = trollmColors(dark)
            checkText("body", colors.onBackground, colors.background)
            checkText("metadata", colors.onSurfaceVariant, colors.surface)
            checkText("secondary button", colors.primary, colors.background)
            checkText("neutral", colors.onSurfaceVariant, colors.surfaceVariant)
            checkText("information", colors.onPrimaryContainer, colors.primaryContainer)
            checkText("success", colors.onTertiaryContainer, colors.tertiaryContainer)
            checkText("warning", colors.onSecondaryContainer, colors.secondaryContainer)
            checkText("error", colors.onErrorContainer, colors.errorContainer)
        }
    }
}
