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
import androidx.compose.ui.unit.dp
import com.trollm.app.IncomingShare
import com.trollm.app.ShareTarget

@Composable
internal fun ShareIntakeDialog(
    incoming: IncomingShare?,
    matches: List<ShareTarget>?,
    busy: Boolean,
    error: String?,
    onSelect: (ShareTarget) -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(nativeString(R.string.open_shared_input)) },
        text = {
            Column(
                Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                when {
                    error != null -> Text(error)
                    busy -> Text(nativeString(R.string.saving_shared_files))
                    incoming == null -> Text(nativeString(R.string.this_share_could_not_be_read))
                    matches == null -> Text(nativeString(R.string.checking_installed_flows))
                    matches.isEmpty() -> Text(nativeString(R.string.no_available_flow_accepts_this_share))
                    else -> {
                        if (incoming is IncomingShare.Files) {
                            Text(nativeString(R.string.choose_a_flow_to_copy_the_shared))
                        } else {
                            Text(nativeString(R.string.choose_a_flow_to_review_the_input))
                        }
                        matches.forEach { target ->
                            TextButton(onClick = { onSelect(target) }) {
                                Column {
                                    Text(target.setup.title)
                                    val duplicate = matches.count { it.setup.title == target.setup.title } > 1
                                    target.revisionPrefix(duplicate)?.let { prefix ->
                                        Text(nativeString(R.string.version_value_value, target.flow.version, prefix),
                                            style = MaterialTheme.typography.bodySmall)
                                    }
                                    if (target.usesRemote) {
                                        val connections = target.setup.connections.keys.joinToString()
                                            .ifEmpty { nativeString(R.string.configured_remote_tools) }
                                        Text(nativeString(R.string.uses_value_after_start_run, connections), style = MaterialTheme.typography.bodySmall)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text(nativeString(R.string.cancel)) }
        },
    )
}
