package com.trollm.app.ui

import androidx.annotation.DrawableRes
import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.unit.dp
import com.trollm.app.R

internal enum class ThemeMode(val key: String, @StringRes val label: Int, @DrawableRes val icon: Int) {
    System("system", R.string.theme_system, R.drawable.ic_theme_system),
    Light("light", R.string.theme_light, R.drawable.ic_theme_light),
    Dark("dark", R.string.theme_dark, R.drawable.ic_theme_dark);

    fun isDark(systemDark: Boolean): Boolean = when (this) {
        System -> systemDark
        Light -> false
        Dark -> true
    }

    companion object {
        fun fromKey(key: String?): ThemeMode = entries.firstOrNull { it.key == key } ?: System
    }
}

@Composable
internal fun ThemePicker(mode: ThemeMode, choose: (ThemeMode) -> Unit) {
    var expanded by remember { mutableStateOf(false) }
    val title = stringResource(R.string.color_theme)
    val current = stringResource(mode.label)
    Box {
        IconButton(onClick = { expanded = true }, modifier = Modifier.size(48.dp).semantics {
            contentDescription = title
            stateDescription = current
        }) {
            BoardGlyph(mode.icon, Modifier.size(24.dp), tint = MaterialTheme.colorScheme.primary)
        }
        DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
            ThemeMode.entries.forEach { option ->
                val active = mode == option
                DropdownMenuItem(
                    text = { Text(stringResource(option.label)) },
                    leadingIcon = { BoardGlyph(option.icon) },
                    trailingIcon = { RadioButton(selected = active, onClick = null) },
                    modifier = Modifier.heightIn(min = 48.dp).semantics {
                        role = Role.RadioButton
                        selected = active
                    },
                    onClick = {
                        expanded = false
                        choose(option)
                    },
                )
            }
        }
    }
}
