package com.trollm.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.trollm.app.FlowSetup
import com.trollm.app.SingleFlowSelection
import uniffi.trollm_uniffi.FlowInfo

internal data class SingleFlowOption(
    val flow: FlowInfo, val installation: String, val setup: FlowSetup?, val usesRemote: Boolean,
)

internal fun singleFlowSelectionEnabled(credentialReady: Boolean, option: SingleFlowOption?): Boolean =
    credentialReady && option != null

@Composable
internal fun SingleFlowSetupDialog(
    choices: List<SingleFlowOption>?,
    credentialReady: Boolean,
    error: String?,
    onSelect: (SingleFlowSelection) -> Unit,
    onDismiss: () -> Unit,
) {
    var chosen by remember { mutableStateOf<SingleFlowOption?>(null) }
    var receive by remember(chosen) { mutableStateOf(false) }
    var send by remember(chosen) { mutableStateOf(false) }
    var remote by remember(chosen) { mutableStateOf(false) }
    val option = chosen
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Set up single-flow mode") },
        text = {
            Column(
                Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                when {
                    !credentialReady -> Text("Set a device screen lock before enabling single-flow mode.")
                    option != null -> {
                        Text(option.setup?.title ?: option.flow.id)
                        Text("Version ${option.flow.version} · ${option.installation.take(12)}",
                            style = MaterialTheme.typography.bodySmall)
                        if (option.setup?.sharing?.receive?.isNotEmpty() == true) {
                            PermissionChoice("Allow shared input from other apps", receive) { receive = it }
                        }
                        if (option.setup?.sharing?.send?.isNotEmpty() == true) {
                            PermissionChoice("Allow sharing declared results", send) { send = it }
                        }
                        if (option.usesRemote) {
                            PermissionChoice("Allow this flow’s configured remote tools", remote) { remote = it }
                            if (!remote) Text("Remote tools off. Local steps can run. If a later step needs a remote tool, the run will stop.")
                        }
                        TextButton(onClick = { chosen = null }) { Text("Choose a different flow") }
                    }
                    choices == null -> Text("Verifying installed flows…")
                    choices.isEmpty() -> Text("Install a flow and prepare its models or connections first.")
                    else -> {
                        Text("Choose the prepared flow an operator will use.")
                        choices.forEach { candidate ->
                            TextButton(onClick = { chosen = candidate }) {
                                Column {
                                    Text(candidate.setup?.title ?: candidate.flow.id)
                                    Text("Version ${candidate.flow.version} · ${candidate.installation.take(12)}",
                                        style = MaterialTheme.typography.bodySmall)
                                }
                            }
                        }
                    }
                }
                error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            }
        },
        confirmButton = {
            TextButton(
                enabled = singleFlowSelectionEnabled(credentialReady, option),
                onClick = {
                    val selected = checkNotNull(option)
                    onSelect(SingleFlowSelection(selected.flow, selected.installation, receive, send, remote))
                },
            ) { Text("Enable single-flow mode") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun PermissionChoice(label: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Checkbox(checked = checked, onCheckedChange = onChange)
        Text(label)
    }
}
