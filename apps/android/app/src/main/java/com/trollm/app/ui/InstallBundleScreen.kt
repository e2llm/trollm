package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.UiError
import com.trollm.app.localizedUiError
import com.trollm.app.validationUiError
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.trollm.app.BuildConfig
import com.trollm.app.BundleInput
import com.trollm.app.StatusTone
import com.trollm.app.catchingOperation
import com.trollm.app.installedFlow
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.FlowInfo
import uniffi.trollm_uniffi.InstallResult
import uniffi.trollm_uniffi.TrollmRuntime

/** Bounded file import; integrity verification does not establish author identity. */
@Composable
fun InstallBundleScreen(
    runtime: TrollmRuntime,
    onDone: () -> Unit,
    onOpen: ((FlowInfo) -> Unit)? = null,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var installed by remember { mutableStateOf<InstallResult?>(null) }
    var failure by remember { mutableStateOf<UiError?>(null) }
    var busy by remember { mutableStateOf(false) }
    var reviewPin by rememberSaveable { mutableStateOf("") }
    var pendingPin by rememberSaveable { mutableStateOf<String?>(null) }
    val validPin = reviewPin.isEmpty() || Regex("[a-f0-9]{64}").matches(reviewPin)

    var personalRevision by remember { mutableStateOf<Boolean?>(null) }
    val picker = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument(),
    ) { uri ->
        val selectedPin = pendingPin
        pendingPin = null
        if (uri == null) return@rememberLauncherForActivityResult
        if (selectedPin == null) {
            failure = localizedUiError(R.string.choose_the_file_again_to_confirm_its, "Choose the file again to confirm its checksum setting.")
            return@rememberLauncherForActivityResult
        }
        busy = true
        installed = null
        personalRevision = null
        failure = null
        scope.launch {
            val outcome = withContext(Dispatchers.IO) {
                catchingOperation {
                    val bytes = context.contentResolver.openInputStream(uri)?.use { BundleInput.read(it) }
                        ?: error("could not read selected file")
                    BundleInput.verifySelection(bytes, selectedPin)
                    val result = runtime.installFlowBundle(bytes)
                    result to runtime.personalRevisions().firstOrNull { it.flowSha256 == result.flowSha256 }?.active
                }
            }
            installed = outcome.getOrNull()?.first
            personalRevision = outcome.getOrNull()?.second
            failure = outcome.exceptionOrNull()?.let { validationUiError(it,
                nativeMessage(R.string.could_not_read_or_install_this_file, english = "Could not read or install this file.")) }
            busy = false
        }
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        ScreenHeader(title = nativeString(R.string.import_flow_file), onBack = onDone)
        val result = installed
        if (result == null) {
            Text(
                nativeString(R.string.choose_a_tar_flow_bundle_the_app),
                style = MaterialTheme.typography.bodyLarge,
            )
            Text(
                nativeString(R.string.only_import_flows_from_authors_you_trust),
                style = MaterialTheme.typography.bodyMedium,
            )
            if (BuildConfig.DIAGNOSTIC) {
                OutlinedTextField(
                    value = reviewPin, textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Ltr), onValueChange = { reviewPin = it.trim() }, enabled = !busy && pendingPin == null,
                    label = { Text(nativeString(R.string.reviewed_candidate_file_sha_256_optional)) }, singleLine = true,
                    isError = !validPin, modifier = Modifier.fillMaxWidth(),
                )
            }
            PrimaryAction(
                label = nativeString(R.string.choose_file),
                onClick = {
                    pendingPin = if (BuildConfig.DIAGNOSTIC) reviewPin else ""
                    picker.launch(arrayOf("*/*"))
                },
                enabled = !busy && pendingPin == null && validPin,
            )
            if (busy) {
                StatusPanel(
                    nativeString(R.string.verifying_bundle),
                    tone = StatusTone.INFO,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
            }
            failure?.let {
                StatusPanel(
                    nativeString(R.string.import_rejected),
                    it.displaySummary,
                    StatusTone.ERROR,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
                it.details?.let { details -> TechnicalDetails(details) }
            }
        } else {
            StatusPanel(
                title = nativeString(R.string.flow_installed),
                message = nativeString(R.string.value_version_value_value_files_verified_against, result.flowId, result.flowVersion, result.filesVerified),
                tone = StatusTone.SUCCESS,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
            if (personalRevision == true) Text(nativeString(R.string.this_revision_is_active_in_the_library))
            if (personalRevision == false) {
                Text(nativeString(R.string.your_current_revision_is_still_active_you))
                SecondaryAction(nativeString(R.string.make_this_revision_active), enabled = !busy, onClick = {
                    busy = true
                    scope.launch {
                        catchingOperation {
                            withContext(Dispatchers.IO) { runtime.activatePersonalRevision(result.flowSha256, result.installationSha256) }
                        }.onSuccess { personalRevision = true }.onFailure { failure = localizedUiError(R.string.could_not_activate_this_revision, "Could not activate this revision.") }
                        busy = false
                    }
                })
                failure?.let { Text(it.displaySummary, color = MaterialTheme.colorScheme.error) }
            }
            if (onOpen != null) {
                PrimaryAction(nativeString(R.string.open_this_flow), onClick = { onOpen(result.installedFlow()) })
            }
            Text(
                nativeString(R.string.file_checksums_confirm_integrity_against_the_manifest),
                style = MaterialTheme.typography.bodyMedium,
            )
            TechnicalDetails {
                TechnicalField(nativeString(R.string.technical_signature_status), result.signatureStatus)
                TechnicalField(nativeString(R.string.technical_flow_sha256), result.flowSha256)
                TechnicalField(nativeString(R.string.technical_installation_sha256), result.installationSha256)
            }
            SecondaryAction(
                label = nativeString(R.string.import_another_flow),
                onClick = {
                    installed = null
                    reviewPin = ""
                },
            )
        }
    }
}
