package com.trollm.app.ui

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.dp
import com.trollm.app.AnswerReport
import com.trollm.app.AnswerReportClient
import com.trollm.app.R
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** A dismissed notice must never start work. Do not save a pending action across process death. */
@Composable
internal fun rememberModelWarning(): (() -> Unit) -> Unit {
    val context = LocalContext.current.applicationContext
    val preferences = remember(context) {
        context.getSharedPreferences("model-notices", Context.MODE_PRIVATE)
    }
    val flag = "seen-v1"
    var pending by remember { mutableStateOf<(() -> Unit)?>(null) }
    if (pending != null) {
        AlertDialog(
            onDismissRequest = { pending = null },
            title = { Text(stringResource(R.string.report_warning_title)) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(stringResource(R.string.report_warning_body))
                    Text(stringResource(R.string.report_warning_help))
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val proceed = pending
                    pending = null
                    if (proceed != null) {
                        preferences.edit().putBoolean(flag, true).apply()
                        proceed()
                    }
                }) { Text(stringResource(R.string.report_continue)) }
            },
            dismissButton = {
                TextButton(onClick = { pending = null }) { Text(stringResource(R.string.report_cancel)) }
            },
        )
    }
    return { action ->
        if (preferences.getBoolean(flag, false)) action()
        else if (pending == null) pending = action
    }
}

@Composable
internal fun ReportAnswerAction(answer: String) {
    if (answer.isBlank()) return
    var open by remember(answer) { mutableStateOf(false) }
    SecondaryAction(stringResource(R.string.report_title), onClick = { open = true })
    if (open) key(answer) { ReportDialog(answer) { open = false } }
}

private val reasonLabels = listOf(
    R.string.report_unsafe,
    R.string.report_misleading,
    R.string.report_private,
    R.string.report_other,
)

@Composable
private fun ReportDialog(answer: String, onDismiss: () -> Unit) {
    // All draft text stays in memory only. Never copy the whole answer to the clipboard or saved state.
    val scope = rememberCoroutineScope()
    var original by remember { mutableStateOf("") }
    var excerpt by remember { mutableStateOf("") }
    var reason by remember { mutableIntStateOf(3) }
    var note by remember { mutableStateOf("") }
    var report by remember { mutableStateOf<AnswerReport?>(null) }
    var invalid by remember { mutableStateOf(false) }
    var submitting by remember { mutableStateOf(false) }
    var sent by remember { mutableStateOf(false) }
    var retry by remember { mutableStateOf(false) }
    val reviewed = report
    AlertDialog(
        onDismissRequest = { if (!submitting) onDismiss() },
        title = { Text(stringResource(if (sent) R.string.report_sent else R.string.report_title)) },
        text = {
            key(reviewed, sent, original.isEmpty()) {
                Column(
                    Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    when {
                        sent -> SelectionContainer {
                            TechnicalField(stringResource(R.string.report_receipt), checkNotNull(reviewed).requestId)
                        }
                        reviewed != null -> {
                            Text(stringResource(R.string.report_recipient))
                            Text(stringResource(reasonLabels[reason]), style = MaterialTheme.typography.titleSmall)
                            Text(reviewed.excerpt, style = MaterialTheme.typography.bodyMedium.copy(textDirection = TextDirection.Content))
                            if (reviewed.note.isNotEmpty()) {
                                Text(stringResource(R.string.report_note), style = MaterialTheme.typography.titleSmall)
                                Text(reviewed.note, style = MaterialTheme.typography.bodyMedium.copy(textDirection = TextDirection.Content))
                            }
                            TechnicalField(stringResource(R.string.report_receipt), reviewed.requestId)
                            if (retry) Text(stringResource(R.string.report_unsure))
                            if (!submitting && !retry) TextButton(onClick = { report = null }) {
                                Text(stringResource(R.string.report_edit))
                            }
                        }
                        original.isEmpty() -> PassagePicker(answer) {
                            original = it
                            excerpt = it
                            invalid = false
                        }
                        else -> {
                            Text(stringResource(R.string.report_redact))
                            OutlinedTextField(
                                textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Content),
                                value = excerpt,
                                onValueChange = { if (AnswerReport.redacted(original, it)) excerpt = it },
                                label = { Text(stringResource(R.string.report_excerpt)) },
                                maxLines = 5,
                            )
                            TextButton(onClick = { original = ""; excerpt = ""; invalid = false }) {
                                Text(stringResource(R.string.report_choose_again))
                            }
                            Text(stringResource(R.string.report_kind))
                            reasonLabels.forEachIndexed { index, label ->
                                Row(
                                    Modifier.fillMaxWidth().selectable(
                                        reason == index, onClick = { reason = index }, role = Role.RadioButton,
                                    ).padding(vertical = 8.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                                ) {
                                    RadioButton(selected = reason == index, onClick = null)
                                    Text(stringResource(label))
                                }
                            }
                            OutlinedTextField(
                                textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Content),
                                value = note, onValueChange = { if (it.length <= AnswerReport.MAX_NOTE) note = it },
                                label = { Text(stringResource(R.string.report_note)) }, maxLines = 4,
                            )
                            if (invalid) Text(stringResource(R.string.report_invalid), color = MaterialTheme.colorScheme.error)
                        }
                    }
                }
            }
        },
        confirmButton = {
            when {
                sent -> TextButton(onClick = onDismiss) { Text(stringResource(R.string.close)) }
                reviewed != null -> TextButton(
                    enabled = !submitting,
                    onClick = {
                        if (!submitting && !sent) {
                            submitting = true
                            retry = false
                            scope.launch {
                                try {
                                    sent = withContext(Dispatchers.IO) {
                                        try {
                                            AnswerReportClient().send(reviewed)
                                        } catch (_: IOException) {
                                            false
                                        } catch (_: org.json.JSONException) {
                                            false
                                        } catch (_: SecurityException) {
                                            false
                                        }
                                    }
                                    retry = !sent
                                } finally {
                                    submitting = false
                                }
                            }
                        }
                    },
                ) {
                    Text(stringResource(when {
                        submitting -> R.string.report_sending
                        retry -> R.string.report_retry
                        else -> R.string.report_send
                    }))
                }
                original.isNotEmpty() -> TextButton(
                    enabled = excerpt.isNotBlank(),
                    onClick = {
                        report = AnswerReport.review(original, excerpt, AnswerReport.reasons[reason], note)
                        invalid = report == null
                    },
                ) { Text(stringResource(R.string.report_preview)) }
            }
        },
        dismissButton = {
            if (!sent) TextButton(enabled = !submitting, onClick = onDismiss) {
                Text(stringResource(if (retry) R.string.close else R.string.report_cancel))
            }
        },
    )
}

@Composable
private fun PassagePicker(answer: String, onSelected: (String) -> Unit) {
    val starts = remember(answer) {
        buildList {
            var at = 0
            add(at)
            while (at < answer.length) {
                at = (at + 4096).coerceAtMost(answer.length)
                if (at < answer.length && answer[at - 1].isHighSurrogate() && answer[at].isLowSurrogate()) at--
                add(at)
            }
        }
    }
    var page by remember { mutableIntStateOf(0) }
    val part = remember(page) { answer.substring(starts[page], starts[page + 1]) }
    var selection by remember(page) { mutableStateOf(TextFieldValue(part)) }
    Text(stringResource(R.string.report_select_help))
    if (starts.size > 2) {
        Text(stringResource(R.string.report_page, page + 1, starts.size - 1))
        Row {
            TextButton(onClick = { page-- }, enabled = page > 0) { Text(stringResource(R.string.previous_page)) }
            TextButton(onClick = { page++ }, enabled = page < starts.size - 2) { Text(stringResource(R.string.next_page)) }
        }
    }
    OutlinedTextField(
        value = selection, onValueChange = { if (it.text == part) selection = it },
        textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Content),
        readOnly = true, maxLines = 7,
        label = { Text(stringResource(R.string.report_select)) },
    )
    val selected = AnswerReport.selection(part, selection.selection.min, selection.selection.max)
    if (selection.selection.length > AnswerReport.MAX_EXCERPT) Text(stringResource(R.string.report_too_long))
    PrimaryAction(stringResource(R.string.report_use), enabled = selected != null, onClick = { selected?.let(onSelected) })
}
