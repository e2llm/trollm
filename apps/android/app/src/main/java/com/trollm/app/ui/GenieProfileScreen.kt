package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

import android.content.Context
import android.util.AtomicFile
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.trollm.app.DeviceDiagnostics
import com.trollm.app.GenieDevice
import com.trollm.app.GenieProfile
import com.trollm.app.catchingOperation
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
internal fun GenieProfileScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var profile by remember { mutableStateOf<GenieProfile?>(null) }
    var pending by remember { mutableStateOf<GenieProfile?>(null) }
    var status by remember { mutableStateOf<NativeMessage?>(null) }
    var busy by remember { mutableStateOf(false) }
    var configureReceiver by remember { mutableStateOf(false) }
    var receiver by remember { mutableStateOf(DeviceDiagnostics.receiver(context)) }
    var uploadedSha by remember(receiver) { mutableStateOf<String?>(null) }
    var confirm by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(context) {
        profile = withContext(Dispatchers.IO) {
            runCatching {
                storedProfile(context).openRead().use { GenieProfile(GenieProfile.read(it), GenieDevice.current()) }
            }.getOrNull()
        }
    }
    val envelope = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) {
            pending = null
            busy = true
            scope.launch {
                catchingOperation {
                    withContext(Dispatchers.IO) {
                        checkNotNull(context.contentResolver.openInputStream(uri)).use {
                            GenieProfile(GenieProfile.read(it), GenieDevice.current())
                        }
                    }
                }.onSuccess {
                    pending = it
                    status = nativeMessage(R.string.choose_the_original_genie_profile_json_to)
                }.onFailure { status = nativeMessage(R.string.the_selected_envelope_is_invalid_or_belongs) }
                busy = false
            }
        }
    }
    val original = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val selected = pending
        if (uri != null && selected != null) {
            busy = true
            scope.launch {
                catchingOperation {
                    withContext(Dispatchers.IO) {
                        checkNotNull(context.contentResolver.openInputStream(uri)).use {
                            selected.verifyOriginal(GenieProfile.read(it))
                        }
                        val file = storedProfile(context)
                        val output = file.startWrite()
                        try {
                            output.write(selected.bytes)
                            file.finishWrite(output)
                        } catch (error: Exception) {
                            file.failWrite(output)
                            throw error
                        }
                    }
                }.onSuccess {
                    pending = null
                    profile = selected
                    uploadedSha = null
                    status = nativeMessage(R.string.verified_and_saved_on_this_device)
                }.onFailure { status = nativeMessage(R.string.the_original_profile_could_not_be_verified) }
                busy = false
            }
        }
    }
    val save = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/json")) { uri ->
        val selected = profile
        if (uri != null && selected != null) scope.launch {
            status = catchingOperation {
                withContext(Dispatchers.IO) {
                    checkNotNull(context.contentResolver.openOutputStream(uri, "w")).use { it.write(selected.bytes) }
                }
            }.fold({ nativeMessage(R.string.profile_saved) }, { nativeMessage(R.string.profile_could_not_be_saved) })
        }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        ScreenHeader(nativeString(R.string.genie_device_profile), onBack = onBack)
        ContentCard {
            Text(nativeString(R.string.import_the_verified_genie_qairt_envelope_and))
            SecondaryAction(nativeString(R.string.choose_verified_envelope), enabled = !busy, onClick = { envelope.launch(arrayOf("*/*")) })
            if (pending != null) PrimaryAction(
                nativeString(R.string.verify_original_profile), enabled = !busy, onClick = { original.launch(arrayOf("*/*")) },
            )
            profile?.let { saved ->
                Text("Qualcomm Genie · HTP", style = MaterialTheme.typography.titleMedium)
                Text("${saved.device.model} · ${saved.device.soc}")
                Text("${saved.model.getString("name")} · ${saved.model.getString("precision")} · QAIRT ${saved.runtime.getString("qairtVersion")}")
                saved.metrics.keys().asSequence().sorted().forEach { name ->
                    val metric = saved.metrics.getJSONObject(name)
                    Text("${name.replace('-', ' ')} · ${metric.get("value")} ${metric.getString("unit")}")
                }
                TechnicalDetails(saved.document.toString(2))
                SecondaryAction(nativeString(R.string.save_file), enabled = !busy, onClick = { save.launch("trollm-genie-device-profile.json") })
                SecondaryAction(nativeString(R.string.share_profile), enabled = !busy, onClick = {
                    scope.launch {
                        catchingOperation {
                            val share = withContext(Dispatchers.IO) { DeviceDiagnostics.shareIntent(context, saved.bytes) }
                            context.startActivity(share)
                        }.onFailure { status = nativeMessage(R.string.profile_could_not_be_shared) }
                    }
                })
                SecondaryAction(nativeString(R.string.configure_evidence_receiver), enabled = !busy, onClick = { configureReceiver = true })
                if (receiver.isNotBlank()) SecondaryAction(nativeString(R.string.send_profile), enabled = !busy, onClick = { confirm = "store" })
                if (uploadedSha != null) SecondaryAction(nativeString(R.string.queue_mlflow_metrics), enabled = !busy, onClick = { confirm = "mlflow" })
                SecondaryAction(nativeString(R.string.delete_saved_profile), enabled = !busy, destructive = true, onClick = { confirm = "delete" })
            }
            status?.let { Text(it.text()) }
        }
    }

    if (configureReceiver) DiagnosticReceiverDialog(receiver, onClose = { configureReceiver = false }, onUpdate = { receiver = it })
    val selected = profile
    confirm?.takeIf { selected != null }?.let { action ->
        val saved = checkNotNull(selected)
        val destination = receiver
        AlertDialog(
            onDismissRequest = { confirm = null },
            title = { Text(when (action) { "store" -> nativeString(R.string.send_profile_61366); "mlflow" -> nativeString(R.string.queue_mlflow_metrics_3e884); else -> nativeString(R.string.delete_profile) }) },
            text = { Text(when (action) {
                "store" -> nativeString(R.string.send_the_reviewed_qualcomm_profile_to_value, destination)
                "mlflow" -> nativeString(R.string.ask_value_to_publish_the_vendor_metrics, destination)
                else -> nativeString(R.string.remove_this_device_s_saved_copy)
            }) },
            confirmButton = {
                TextButton(enabled = !busy, onClick = {
                    confirm = null
                    busy = true
                    scope.launch {
                        val result = catchingOperation {
                            withContext(Dispatchers.IO) {
                                when (action) {
                                    "store" -> DeviceDiagnostics.upload(context, destination, saved.bytes)
                                    "mlflow" -> DeviceDiagnostics.queueDelivery(context, destination, checkNotNull(uploadedSha), "mlflow", false)
                                    else -> storedProfile(context).delete()
                                }
                            }
                        }
                        if (result.isSuccess) {
                            if (action == "store") uploadedSha = DeviceDiagnostics.sha256(saved.bytes)
                            if (action == "delete") {
                                profile = null
                                uploadedSha = null
                            }
                            status = when (action) { "store" -> nativeMessage(R.string.profile_stored); "mlflow" -> nativeMessage(R.string.delivery_queued); else -> nativeMessage(R.string.saved_profile_removed) }
                        } else status = nativeMessage(R.string.the_profile_action_could_not_be_completed)
                        busy = false
                    }
                }) { Text(nativeString(R.string.confirm)) }
            },
            dismissButton = { TextButton(onClick = { confirm = null }) { Text(nativeString(R.string.cancel)) } },
        )
    }
}

private fun storedProfile(context: Context): AtomicFile = AtomicFile(File(context.filesDir, "verified-genie-profile.json"))
