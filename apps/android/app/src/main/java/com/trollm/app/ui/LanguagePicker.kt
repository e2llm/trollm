package com.trollm.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.material3.LocalTextStyle
import androidx.compose.ui.unit.dp
import com.trollm.app.R
import com.trollm.app.selectAppLanguage
import com.trollm.app.selectedAppLanguage
import com.trollm.app.nativeString

internal data class AppLanguage(val tag: String, val name: String)

// Autonyms are a navigation aid for returning to a familiar language.
internal val appLanguages = listOf(
    AppLanguage("en", "English"),
    AppLanguage("ar", "العربية"),
    AppLanguage("bn", "বাংলা"),
    AppLanguage("de", "Deutsch"),
    AppLanguage("es", "Español"),
    AppLanguage("es-419", "Español (Latinoamérica)"),
    AppLanguage("fa-IR", "فارسی"),
    AppLanguage("fil-PH", "Filipino"),
    AppLanguage("fr", "Français"),
    AppLanguage("he", "עברית"),
    AppLanguage("hi-IN", "हिन्दी"),
    AppLanguage("id-ID", "Bahasa Indonesia"),
    AppLanguage("ja", "日本語"),
    AppLanguage("ko", "한국어"),
    AppLanguage("mr-IN", "मराठी"),
    AppLanguage("ms-MY", "Bahasa Melayu"),
    AppLanguage("pt", "Português (Portugal)"),
    AppLanguage("pt-BR", "Português (Brasil)"),
    AppLanguage("ru", "Русский"),
    AppLanguage("sw", "Kiswahili"),
    AppLanguage("ta-IN", "தமிழ்"),
    AppLanguage("te-IN", "తెలుగు"),
    AppLanguage("th-TH", "ไทย"),
    AppLanguage("tr-TR", "Türkçe"),
    AppLanguage("uk", "Українська"),
    AppLanguage("ur-PK", "اردو"),
    AppLanguage("uz-Latn-UZ", "O‘zbekcha"),
    AppLanguage("vi-VN", "Tiếng Việt"),
    AppLanguage("zh-Hans", "简体中文"),
)

@Composable
internal fun LanguagePicker(onDismiss: () -> Unit) {
    val context = LocalContext.current
    // Read configuration to recheck the platform value on OS-language changes.
    LocalConfiguration.current
    val selected = selectedAppLanguage(context)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(nativeString(R.string.select_language)) },
        text = {
            LazyColumn(Modifier.heightIn(max = 420.dp).selectableGroup()) {
                item {
                    Text(nativeString(R.string.model_language_support), Modifier.padding(bottom = 12.dp))
                }
                item {
                    LanguageChoice(nativeString(R.string.follow_system), selected == null) {
                        selectAppLanguage(context, null)
                        onDismiss()
                    }
                }
                items(appLanguages, key = { it.tag }) { language ->
                    LanguageChoice(language.name, selected.equals(language.tag, ignoreCase = true)) {
                        selectAppLanguage(context, language.tag)
                        onDismiss()
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text(nativeString(R.string.close)) } },
    )
}

@Composable
private fun LanguageChoice(name: String, selected: Boolean, onChoose: () -> Unit) {
    androidx.compose.foundation.layout.Row(
        modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .selectable(selected = selected, role = Role.RadioButton, onClick = onChoose)
            .padding(vertical = 8.dp),
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        RadioButton(selected = selected, onClick = null)
        Text(name, style = LocalTextStyle.current.copy(textDirection = TextDirection.Content))
    }
}
