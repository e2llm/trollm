package com.trollm.app.ui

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
        title = { Text("Open shared input") },
        text = {
            Column(
                Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                when {
                    error != null -> Text(error)
                    busy -> Text("Saving shared files…")
                    incoming == null -> Text("This share could not be read.")
                    matches == null -> Text("Checking installed flows…")
                    matches.isEmpty() -> Text("No available flow accepts this share.")
                    else -> {
                        if (incoming is IncomingShare.Files) {
                            Text("Choose a flow to copy the shared files into private storage for review.")
                        } else {
                            Text("Choose a flow to review the input before starting a run.")
                        }
                        matches.forEach { target ->
                            TextButton(onClick = { onSelect(target) }) {
                                Column {
                                    Text(target.setup.title)
                                    if (matches.count { it.setup.title == target.setup.title } > 1) {
                                        Text("Version ${target.flow.version} · ${target.flow.sha256.take(12)}",
                                            style = MaterialTheme.typography.bodySmall)
                                    }
                                    if (target.usesRemote) {
                                        val connections = target.setup.connections.keys.joinToString()
                                            .ifEmpty { "configured remote tools" }
                                        Text("Uses $connections after Start run.", style = MaterialTheme.typography.bodySmall)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("Cancel") }
        },
    )
}
