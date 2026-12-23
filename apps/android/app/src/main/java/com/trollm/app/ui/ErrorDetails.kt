package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeString

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.dp
import com.trollm.app.StatusTone
import com.trollm.app.UiError

@Composable
fun TechnicalDetails(details: String) {
    TechnicalDetails {
        key(details) {
            Text(details, fontFamily = FontFamily.Monospace,
                style = MaterialTheme.typography.bodySmall.copy(textDirection = TextDirection.Content))
        }
    }
}

@Composable
internal fun TechnicalDetails(content: @Composable () -> Unit) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    DisclosureRow(nativeString(R.string.technical_details), expanded) { expanded = !expanded }
    if (expanded) {
        Surface(
            color = MaterialTheme.colorScheme.surfaceVariant,
            contentColor = MaterialTheme.colorScheme.onSurfaceVariant,
            shape = MaterialTheme.shapes.medium,
            modifier = Modifier.fillMaxWidth(),
        ) {
            SelectionContainer {
                Column(Modifier.heightIn(max = 200.dp).verticalScroll(rememberScrollState()).padding(12.dp)) {
                    content()
                }
            }
        }
    }
}

/** The label and selectable original value have independent paragraph directions.
 * No directional control characters become part of a copied identifier. */
@Composable
internal fun TechnicalField(label: String, value: String, direction: TextDirection = TextDirection.Ltr) {
    Column(Modifier.fillMaxWidth().padding(bottom = 6.dp)) {
        Text(label, style = MaterialTheme.typography.bodySmall)
        Text(value, fontFamily = FontFamily.Monospace,
            style = MaterialTheme.typography.bodySmall.copy(textDirection = direction))
    }
}

@Composable
fun OperationError(error: UiError) {
    Column {
        StatusPanel(error.displaySummary, tone = StatusTone.ERROR)
        error.details?.let { TechnicalDetails(it) }
    }
}
