package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeString
import com.trollm.app.UiError
import com.trollm.app.validationUiError
import com.trollm.app.nativeMessage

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
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.mapSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextDirection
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
    // Keep unsaved model and connection field edits across recreation. Restore
    // only a draft for the same effective model and connection identities.
    val modelIdentity = effective.models.entries.flatMap { (slot, model) ->
        listOf(slot, model.url, model.sha256, model.sizeBytes.toString(), model.ctx.toString(),
            model.temperature.toString(), model.topP.toString())
    }
    val modelSaver = remember(modelIdentity) {
        listSaver<Map<String, ModelOverrideDraft>, String>(
            save = { drafts ->
                modelIdentity + drafts.entries.flatMap { (slot, draft) ->
                    listOf(slot, draft.url, draft.sha256, draft.sizeBytes, draft.ctx, draft.temperature, draft.topP)
                }
            },
            restore = { saved ->
                val fields = saved.drop(modelIdentity.size)
                if (saved.take(modelIdentity.size) != modelIdentity || fields.size % 7 != 0) null
                else fields.chunked(7).associate { values ->
                    values[0] to ModelOverrideDraft(values[1], values[2], values[3], values[4], values[5], values[6])
                }.takeIf { it.keys == effective.models.keys }
            },
        )
    }
    val originalConnections = effective.connections.mapValues { (_, connection) -> connection.url }
    val connectionSaver = remember(originalConnections) {
        mapSaver<Map<String, String>>(
            save = { edits ->
                originalConnections.mapKeys { "original:${it.key}" } + edits.mapKeys { "draft:${it.key}" }
            },
            restore = { saved ->
                val original = saved.filterKeys { it.startsWith("original:") }.mapKeys { it.key.removePrefix("original:") }
                val draft = saved.filterKeys { it.startsWith("draft:") }.mapKeys { it.key.removePrefix("draft:") }
                if (original != originalConnections || draft.keys != originalConnections.keys ||
                    draft.values.any { it !is String }) null else draft.mapValues { it.value as String }
            },
        )
    }
    var models by rememberSaveable(effective, resetKey, stateSaver = modelSaver) {
        mutableStateOf(effective.models.mapValues { (_, model) -> ModelOverrideDraft.from(model) })
    }
    var connections by rememberSaveable(effective, resetKey, stateSaver = connectionSaver) {
        mutableStateOf(originalConnections)
    }
    var error by remember(effective, resetKey) { mutableStateOf<UiError?>(null) }
    ContentCard {
        SectionHeading(nativeString(R.string.advanced_settings))
        if (!enabled) Text(
            if (effective.models.isEmpty()) nativeString(R.string.settings_are_being_checked) else nativeString(R.string.settings_are_locked_while_models_are_downloading),
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
        effective.models.forEach { (slot, _) ->
            val draft = models.getValue(slot)
            fun update(value: ModelOverrideDraft) { models = models + (slot to value); error = null }
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    effective.modelDisplayLabel(slot, defaults, localize = true),
                    style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.semantics { heading() },
                )
                SettingField(nativeString(R.string.model_url), draft.url, enabled, KeyboardType.Uri) { update(draft.copy(url = it)) }
                SettingField(nativeString(R.string.sha_256_checksum), draft.sha256, enabled, KeyboardType.Ascii) { update(draft.copy(sha256 = it)) }
                SettingField(nativeString(R.string.expected_size_bytes), draft.sizeBytes, enabled, KeyboardType.Number) { update(draft.copy(sizeBytes = it)) }
                SettingField(nativeString(R.string.context_window_tokens), draft.ctx, enabled, KeyboardType.Number) { update(draft.copy(ctx = it)) }
                SettingField(nativeString(R.string.temperature), draft.temperature, enabled) { update(draft.copy(temperature = it)) }
                SettingField(nativeString(R.string.top_p), draft.topP, enabled) { update(draft.copy(topP = it)) }
            }
        }
        effective.signInConnections.forEach { (name, _) ->
            SettingField(nativeString(R.string.value_endpoint_url, name), connections.getValue(name), enabled, KeyboardType.Uri) {
                connections = connections + (name to it)
                error = null
            }
        }
        error?.let {
            Text(it.displaySummary, color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            it.details?.let { details -> TechnicalDetails(details) }
        }
        PrimaryAction(nativeString(R.string.save_settings), enabled = enabled, onClick = {
            try {
                val updated = defaults.copy(
                    models = defaults.models.mapValues { (slot, model) -> models.getValue(slot).applyTo(model) },
                    connections = defaults.connections.mapValues { (name, connection) -> connection.copy(url = connections.getValue(name)) },
                )
                // Validate connection URLs and preserve pinned descriptor metadata.
                onSave(FlowSetupOverrides.between(defaults, updated).applyTo(defaults))
                error = null
            } catch (failure: Exception) {
                error = validationUiError(failure, nativeMessage(R.string.check_the_advanced_settings,
                    english = "Check the advanced settings."))
            }
        })
        SecondaryAction(nativeString(R.string.restore_defaults), enabled = enabled, onClick = { error = null; onRestore() })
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
        textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Ltr),
        onValueChange = onChange,
        enabled = enabled,
        label = { Text(label) },
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType, autoCorrectEnabled = false),
        singleLine = true,
        shape = MaterialTheme.shapes.medium,
        modifier = Modifier.fillMaxWidth(),
    )
}
