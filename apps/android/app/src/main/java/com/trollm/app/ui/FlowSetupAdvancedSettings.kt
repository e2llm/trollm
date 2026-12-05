package com.trollm.app.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.trollm.app.FlowSetup
import com.trollm.app.FlowSetupOverrides
import com.trollm.app.ModelOverrideDraft
import com.trollm.app.modelDisplayLabel

@Composable
fun FlowSetupAdvancedSettings(
    defaults: FlowSetup,
    effective: FlowSetup,
    resetKey: Int,
    enabled: Boolean,
    onSave: (FlowSetup) -> Unit,
    onRestore: () -> Unit,
) {
    var models by remember(effective, resetKey) { mutableStateOf(effective.models.mapValues { (_, model) -> ModelOverrideDraft.from(model) }) }
    var connections by remember(effective, resetKey) { mutableStateOf(effective.connections.mapValues { (_, connection) -> connection.url }) }
    var error by remember(effective, resetKey) { mutableStateOf<String?>(null) }
    ContentCard {
        SectionHeading("Advanced settings")
        if (!enabled) Text(
            if (effective.models.isEmpty()) "Settings are being checked." else "Settings are locked while models are downloading or being checked.",
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
        effective.models.forEach { (slot, _) ->
            val draft = models.getValue(slot)
            fun update(value: ModelOverrideDraft) { models = models + (slot to value); error = null }
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    effective.modelDisplayLabel(slot, defaults),
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.semantics { heading() },
                )
                SettingField("Model URL", draft.url, enabled, KeyboardType.Uri) { update(draft.copy(url = it)) }
                SettingField("SHA-256 checksum", draft.sha256, enabled, KeyboardType.Ascii) { update(draft.copy(sha256 = it)) }
                SettingField("Expected size (bytes)", draft.sizeBytes, enabled, KeyboardType.Number) { update(draft.copy(sizeBytes = it)) }
                SettingField("Context window (tokens)", draft.ctx, enabled, KeyboardType.Number) { update(draft.copy(ctx = it)) }
                SettingField("Temperature", draft.temperature, enabled) { update(draft.copy(temperature = it)) }
                SettingField("Top P", draft.topP, enabled) { update(draft.copy(topP = it)) }
            }
        }
        effective.signInConnections.forEach { (name, _) ->
            SettingField("$name endpoint URL", connections.getValue(name), enabled, KeyboardType.Uri) {
                connections = connections + (name to it)
                error = null
            }
        }
        error?.let {
            Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
        PrimaryAction("Save settings", enabled = enabled, onClick = {
            try {
                val updated = defaults.copy(
                    models = defaults.models.mapValues { (slot, model) -> models.getValue(slot).applyTo(model) },
                    connections = defaults.connections.mapValues { (name, connection) -> connection.copy(url = connections.getValue(name)) },
                )
                // Validate connection URLs and preserve pinned descriptor metadata.
                onSave(FlowSetupOverrides.between(defaults, updated).applyTo(defaults))
                error = null
            } catch (failure: IllegalArgumentException) {
                error = failure.message ?: "Check the advanced settings."
            } catch (_: Exception) {
                error = "Check the advanced settings."
            }
        })
        SecondaryAction("Restore defaults", enabled = enabled, onClick = { error = null; onRestore() })
    }
}

@Composable
private fun SettingField(
    label: String,
    value: String,
    enabled: Boolean,
    keyboardType: KeyboardType = KeyboardType.Text,
    onChange: (String) -> Unit,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        enabled = enabled,
        label = { Text(label) },
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType, autoCorrectEnabled = false),
        singleLine = true,
        shape = MaterialTheme.shapes.medium,
        modifier = Modifier.fillMaxWidth(),
    )
}
