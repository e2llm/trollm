package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeString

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
        title = { Text(nativeString(R.string.set_up_single_flow_mode)) },
        text = {
            Column(
                Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                when {
                    !credentialReady -> Text(nativeString(R.string.set_a_device_screen_lock_before_enabling))
                    option != null -> {
                        Text(option.setup?.title ?: option.flow.id)
                        Text(nativeString(R.string.version_value_value, option.flow.version, option.installation.take(12)),
                            style = MaterialTheme.typography.bodySmall)
                        if (option.setup?.sharing?.receive?.isNotEmpty() == true) {
                            PermissionChoice(nativeString(R.string.allow_shared_input_from_other_apps), receive) { receive = it }
                        }
                        if (option.setup?.sharing?.send?.isNotEmpty() == true) {
                            PermissionChoice(nativeString(R.string.allow_sharing_declared_results), send) { send = it }
                        }
                        if (option.usesRemote) {
                            PermissionChoice(nativeString(R.string.allow_this_flow_s_configured_remote_tools), remote) { remote = it }
                            if (!remote) Text(nativeString(R.string.remote_tools_off_local_steps_can_run))
                        }
                        TextButton(onClick = { chosen = null }) { Text(nativeString(R.string.choose_a_different_flow)) }
                    }
                    choices == null -> Text(nativeString(R.string.verifying_installed_flows))
                    choices.isEmpty() -> Text(nativeString(R.string.install_a_flow_and_prepare_its_models))
                    else -> {
                        Text(nativeString(R.string.choose_the_prepared_flow_an_operator_will))
                        choices.forEach { candidate ->
                            TextButton(onClick = { chosen = candidate }) {
                                Column {
                                    Text(candidate.setup?.title ?: candidate.flow.id)
                                    Text(nativeString(R.string.version_value_value, candidate.flow.version, candidate.installation.take(12)),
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
            ) { Text(nativeString(R.string.enable_single_flow_mode)) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text(nativeString(R.string.cancel)) } },
    )
}

@Composable
private fun PermissionChoice(label: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Checkbox(checked = checked, onCheckedChange = onChange)
        Text(label)
    }
}
