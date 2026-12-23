package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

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
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.trollm.app.MorayFailure
import com.trollm.app.MorayProfile
import com.trollm.app.MoraySource
import com.trollm.app.MorayMachineInstallation
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.runInterruptible
import org.json.JSONObject
import uniffi.trollm_uniffi.TrollmRuntime

/** Explicit known-publication selection; opening this screen starts no run. */
private fun sourceFailureMessage(code: String): NativeMessage = when {
    code == "PUBLICATION_EXPIRED" -> nativeMessage(R.string.source_publication_expired, code)
    code == "PUBLICATION_REVOKED" -> nativeMessage(R.string.source_publication_revoked, code)
    code == "NO_EXPORT" || code == "CONSUMER_REVISION_UNSUPPORTED" ->
        nativeMessage(R.string.source_publication_unsupported, code)
    code in setOf("SOURCE_RECONNECT_REQUIRED", "SOURCE_MACHINE_PROVISIONING_REQUIRED",
        "SOURCE_MACHINE_PROVISIONING_INVALID", "SOURCE_MACHINE_CREDENTIAL_CHANGED",
        "SOURCE_MACHINE_PROFILE_MISMATCH", "SOURCE_MACHINE_OWNER_MISMATCH", "SOURCE_MACHINE_REPORTER_MISMATCH") ->
        nativeMessage(R.string.source_machine_authentication_failed, code)
    code.endsWith("_STOP_UNCONFIRMED") || code == "SOURCE_MACHINE_TEARDOWN_UNCONFIRMED" ->
        nativeMessage(R.string.source_operation_stop_unconfirmed, code)
    code in setOf("SOURCE_TRANSPORT_UNAVAILABLE", "SOURCE_MACHINE_TRANSPORT_UNAVAILABLE",
        "SOURCE_MACHINE_TIMEOUT", "SOURCE_MACHINE_TLS_FAILED") ->
        nativeMessage(R.string.source_connection_unavailable, code)
    else -> nativeMessage(R.string.source_operation_error_code, code)
}

@Composable
fun MoraySourceScreen(runtime: TrollmRuntime, onOpen: (JSONObject) -> Unit, onBack: () -> Unit) {
    val context = LocalContext.current
    val installationId = remember(context) { MorayMachineInstallation.deviceId(context) }
    val prefs = remember { context.getSharedPreferences("moray-source-profile", 0) }
    var api by remember { mutableStateOf(prefs.getString("api", "") ?: "") }
    var issuer by remember { mutableStateOf(prefs.getString("issuer", "") ?: "") }
    var client by remember { mutableStateOf(prefs.getString("client", "") ?: "") }
    var publication by remember { mutableStateOf(prefs.getString("publication", "") ?: "") }
    var busy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<NativeMessage?>(null) }
    val scope = rememberCoroutineScope()
    fun perform(work: suspend (MorayProfile) -> Unit) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                val profile = MorayProfile(api, issuer, client, com.trollm.app.BuildConfig.SOURCE_REVISION)
                withContext(Dispatchers.IO) {
                    check(prefs.edit().putString("api", api).putString("issuer", issuer)
                        .putString("client", client).putString("publication", publication).commit())
                }
                work(profile)
            } catch (cancelled: CancellationException) { throw cancelled }
            catch (failure: MorayFailure) { message = sourceFailureMessage(failure.code) }
            catch (_: Exception) { message = nativeMessage(R.string.source_operation_failed_check_the_installed_machine) }
            finally { busy = false }
        }
    }
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        ScreenHeader(nativeString(R.string.moray_source), onBack = onBack.takeUnless { busy })
        ContentCard {
            SectionHeading(nativeString(R.string.machine_connection))
            Text(nativeString(R.string.source_access_uses_a_provisioned_machine_identity), style = MaterialTheme.typography.bodyMedium)
            Text(nativeString(R.string.installation_id_value, installationId), style = MaterialTheme.typography.bodySmall)
            OutlinedTextField(api, { api = it }, label = { Text(nativeString(R.string.publication_api_https_url)) },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            OutlinedTextField(issuer, { issuer = it }, label = { Text(nativeString(R.string.oauth_issuer_https_url)) },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            OutlinedTextField(client, { client = it }, label = { Text(nativeString(R.string.machine_client_id)) },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            SecondaryAction(nativeString(R.string.import_private_machine_provisioning), enabled = !busy, onClick = {
                busy = true
                scope.launch {
                    try {
                        val installed = withContext(Dispatchers.IO) { MorayMachineInstallation.importPrivate(context) }
                        api = installed.api
                        issuer = installed.issuer
                        client = installed.clientId
                        check(prefs.edit().putString("api", api).putString("issuer", issuer).putString("client", client).commit())
                        message = nativeMessage(R.string.machine_identity_provisioned)
                    } catch (cancelled: CancellationException) { throw cancelled }
                    catch (_: Exception) { message = nativeMessage(R.string.private_machine_provisioning_failed_check_the_operator) }
                    finally { busy = false }
                }
            })
            SecondaryAction(nativeString(R.string.remove_local_machine_credential), enabled = !busy, destructive = true, onClick = {
                perform { profile ->
                    withContext(Dispatchers.IO) { MorayMachineInstallation.remove(context, profile) }
                    message = nativeMessage(R.string.local_machine_credential_removed_issued_tokens_retain)
                }
            })
        }
        ContentCard {
            SectionHeading(nativeString(R.string.publication))
            OutlinedTextField(publication, { publication = it }, label = { Text(nativeString(R.string.publication_id)) },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            PrimaryAction(nativeString(R.string.install_selected_publication), enabled = !busy, onClick = {
                perform { profile ->
                    val installed = runInterruptible(Dispatchers.IO) { MoraySource.install(context, profile, publication, runtime) }
                    onOpen(installed)
                }
            })
        }
        message?.let { Text(it.text()) }
    }
}
