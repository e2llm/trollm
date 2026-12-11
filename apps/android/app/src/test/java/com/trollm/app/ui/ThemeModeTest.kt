package com.trollm.app.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class ThemeModeTest {
    @Test
    fun existingInstallsAndUnknownValuesFollowTheSystem() {
        for (key in listOf(null, "unknown", "system")) {
            val mode = ThemeMode.fromKey(key)
            assertEquals(ThemeMode.System, mode)
            for (dark in listOf(false, true)) assertEquals(dark, mode.isDark(dark))
        }
    }

    @Test
    fun explicitChoicesSurviveStorageAndIgnoreChangesToTheSystemTheme() {
        for (mode in ThemeMode.entries) assertEquals(mode, ThemeMode.fromKey(mode.key))
        for (dark in listOf(false, true)) {
            assertEquals(false, ThemeMode.Light.isDark(dark))
            assertEquals(true, ThemeMode.Dark.isDark(dark))
        }
    }
}
