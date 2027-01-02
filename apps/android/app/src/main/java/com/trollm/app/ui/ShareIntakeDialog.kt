package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeString

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.dp
import com.trollm.app.IncomingShare
import com.trollm.app.IncomingShareViewModel.Stage
import com.trollm.app.NoteDelivery
import com.trollm.app.NoteProblem
import com.trollm.app.ShareTarget

@Composable
internal fun ShareIntakeDialog(
    incoming: IncomingShare?,
    matches: List<ShareTarget>?,
    stage: Stage?,
    delivery: NoteDelivery?,
    onConfirmNote: (Stage.NotePreview) -> Unit,
    onSelect: (ShareTarget) -> Unit,
    onDismiss: () -> Unit,
) {
    val preview = stage as? Stage.NotePreview
    val canConfirm = delivery == NoteDelivery.REPLACE || delivery == NoteDelivery.NEW
    val hasNote = matches?.any { it.readsNote } == true
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(nativeString(if (preview != null) R.string.note_preview else R.string.open_shared_input)) },
        text = {
            Column(
                Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                when {
                    stage is Stage.Failed -> Text(stage.message)
                    stage is Stage.NoteFailed -> Text(when (stage.problem) {
                        NoteProblem.ACCESS -> nativeString(R.string.note_access)
                        NoteProblem.FORMAT -> nativeString(R.string.note_format)
                        NoteProblem.SIZE -> nativeString(R.string.note_too_large, stage.limit)
                        NoteProblem.FIELD -> nativeString(R.string.note_too_long)
                        NoteProblem.REVISION -> nativeString(R.string.note_revision)
                    })
                    stage == Stage.Reading -> Text(nativeString(R.string.note_busy))
                    stage == Stage.Copying || stage is Stage.Ready -> Text(nativeString(R.string.saving_shared_files))
                    preview != null -> {
                        Text(preview.target.setup.title, style = MaterialTheme.typography.titleMedium)
                        Text(nativeString(when (delivery) {
                            NoteDelivery.REPLACE -> R.string.note_replace
                            NoteDelivery.NEW -> R.string.note_new_draft
                            NoteDelivery.CHANGED -> R.string.note_revision
                            NoteDelivery.WAIT, null -> R.string.checking_installed_flows
                        }))
                        if (preview.target.usesRemote) RemoteNotice(preview.target)
                        Text(preview.value, style = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Content))
                    }
                    incoming == null -> Text(nativeString(R.string.this_share_could_not_be_read))
                    matches == null -> Text(nativeString(R.string.checking_installed_flows))
                    matches.isEmpty() -> Text(nativeString(R.string.no_available_flow_accepts_this_share))
                    else -> {
                        if (hasNote) {
                            Text(nativeString(R.string.note_choose))
                            Text(nativeString(R.string.note_source), style = MaterialTheme.typography.bodySmall)
                        } else if (incoming is IncomingShare.Files) {
                            Text(nativeString(R.string.choose_a_flow_to_copy_the_shared))
                        } else {
                            Text(nativeString(R.string.choose_a_flow_to_review_the_input))
                        }
                        matches.forEach { target ->
                            TextButton(onClick = { onSelect(target) }) {
                                Column {
                                    Text(target.setup.title)
                                    if (hasNote) {
                                        Text(nativeString(if (target.readsNote) R.string.note_as_text else R.string.note_attach))
                                    }
                                    val duplicate = matches.count { it.setup.title == target.setup.title } > 1
                                    target.revisionPrefix(duplicate)?.let { prefix ->
                                        Text(nativeString(R.string.version_value_value, target.flow.version, prefix),
                                            style = MaterialTheme.typography.bodySmall)
                                    }
                                    if (target.usesRemote) RemoteNotice(target)
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            if (preview != null) {
                TextButton(enabled = canConfirm, onClick = { onConfirmNote(preview) }) { Text(nativeString(R.string.note_as_text)) }
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text(nativeString(R.string.cancel)) } },
    )
}

@Composable
private fun RemoteNotice(target: ShareTarget) {
    val connections = target.setup.connections.keys.joinToString()
        .ifEmpty { nativeString(R.string.configured_remote_tools) }
    Text(nativeString(R.string.uses_value_after_start_run, connections), style = MaterialTheme.typography.bodySmall)
}
