package com.trollm.app.ui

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
    var message by remember { mutableStateOf<String?>(null) }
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
            catch (failure: MorayFailure) { message = failure.code }
            catch (_: Exception) { message = "Source operation failed. Check the installed machine profile." }
            finally { busy = false }
        }
    }
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        ScreenHeader("Moray source", onBack = onBack.takeUnless { busy })
        ContentCard {
            SectionHeading("Machine connection")
            Text("Source access uses a provisioned machine identity.", style = MaterialTheme.typography.bodyMedium)
            Text("Installation ID: $installationId", style = MaterialTheme.typography.bodySmall)
            OutlinedTextField(api, { api = it }, label = { Text("Publication API HTTPS URL") },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            OutlinedTextField(issuer, { issuer = it }, label = { Text("OAuth issuer HTTPS URL") },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            OutlinedTextField(client, { client = it }, label = { Text("Machine client ID") },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            SecondaryAction("Import private machine provisioning", enabled = !busy, onClick = {
                busy = true
                scope.launch {
                    try {
                        val installed = withContext(Dispatchers.IO) { MorayMachineInstallation.importPrivate(context) }
                        api = installed.api
                        issuer = installed.issuer
                        client = installed.clientId
                        check(prefs.edit().putString("api", api).putString("issuer", issuer).putString("client", client).commit())
                        message = "Machine identity provisioned."
                    } catch (cancelled: CancellationException) { throw cancelled }
                    catch (_: Exception) { message = "Private machine provisioning failed. Check the operator installation input." }
                    finally { busy = false }
                }
            })
            SecondaryAction("Remove local machine credential", enabled = !busy, destructive = true, onClick = {
                perform { profile ->
                    withContext(Dispatchers.IO) { MorayMachineInstallation.remove(context, profile) }
                    message = "Local machine credential removed. Issued tokens retain the server's expiry and revocation policy."
                }
            })
        }
        ContentCard {
            SectionHeading("Publication")
            OutlinedTextField(publication, { publication = it }, label = { Text("Publication ID") },
                modifier = Modifier.fillMaxWidth(), singleLine = true, enabled = !busy)
            PrimaryAction("Install selected publication", enabled = !busy, onClick = {
                perform { profile ->
                    val installed = runInterruptible(Dispatchers.IO) { MoraySource.install(context, profile, publication, runtime) }
                    onOpen(installed)
                }
            })
        }
        message?.let { Text(it) }
    }
}
