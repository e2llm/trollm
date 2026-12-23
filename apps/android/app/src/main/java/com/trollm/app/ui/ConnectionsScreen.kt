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
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.TextButton
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.trollm.app.OAuthProblemException
import com.trollm.app.ConnectionInput
import com.trollm.app.StatusTone
import com.trollm.app.SecretsStore
import com.trollm.app.OAuthConnections
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Browser OAuth and manual Bearer setup; saved secrets never enter UI state. */
@Composable
fun ConnectionsScreen(
    onBack: () -> Unit,
    initialServer: String? = null,
    initialEndpoint: String? = null,
) {
    val context = LocalContext.current.applicationContext
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = rememberCoroutineScope()
    var server by rememberSaveable(initialServer) { mutableStateOf(initialServer ?: "e2llm") }
    var endpoint by rememberSaveable(initialEndpoint) {
        mutableStateOf(initialEndpoint ?: "https://mcp.e2llm.com/mcp")
    }
    var token by remember { mutableStateOf("") }
    var saved by remember { mutableStateOf<Boolean?>(null) }
    var savedForEndpoint by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<NativeMessage?>(null) }
    var removeTokenFor by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var store by remember { mutableStateOf<SecretsStore?>(null) }
    var oauth by remember { mutableStateOf<OAuthConnections?>(null) }
    var oauthStatus by remember { mutableStateOf(nativeMessage(R.string.opening_connection_storage)) }
    var refreshStatus by remember { mutableStateOf(0) }
    val endpointError = ConnectionInput.endpointError(endpoint)

    LaunchedEffect(Unit) {
        try {
            store = withContext(Dispatchers.IO) { SecretsStore(context) }
            oauth = withContext(Dispatchers.IO) { OAuthConnections.get(context) }
        } catch (error: kotlinx.coroutines.CancellationException) {
            throw error
        } catch (_: Exception) {
            message = nativeMessage(R.string.could_not_open_connection_storage)
        }
    }

    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP) token = ""
            if (event == Lifecycle.Event.ON_RESUME) refreshStatus++
        }
        lifecycle.addObserver(observer)
        onDispose {
            token = ""
            lifecycle.removeObserver(observer)
        }
    }

    LaunchedEffect(server, endpoint, store, oauth, busy, refreshStatus) {
        saved = null
        savedForEndpoint = false
        if (!ConnectionInput.validServer(server)) {
            oauthStatus = nativeMessage(R.string.enter_a_connection_name_without_whitespace)
            return@LaunchedEffect
        }
        if (endpointError != null) {
            oauthStatus = nativeMessage(R.string.enter_a_valid_https_server_address_to)
            return@LaunchedEffect
        }
        oauthStatus = if (busy) nativeMessage(R.string.updating_connection) else nativeMessage(R.string.opening_connection_storage)
        val secrets = store
        if (!busy && secrets != null && ConnectionInput.validServer(server)) {
            try {
                val status = withContext(Dispatchers.IO) {
                    secrets.hasToken(server) to (secrets.token(server, endpoint) != null)
                }
                saved = status.first
                savedForEndpoint = status.second
                oauthStatus = withContext(Dispatchers.IO) {
                    oauth?.statusMessage(server, endpoint) ?: nativeMessage(R.string.opening_connection_storage)
                }
            } catch (error: kotlinx.coroutines.CancellationException) {
                throw error
            } catch (failure: OAuthProblemException) {
                message = failure.problem.displayText
                oauthStatus = failure.problem.displayText
            } catch (_: Exception) {
                message = nativeMessage(R.string.could_not_read_connection_status)
                oauthStatus = nativeMessage(R.string.check_the_https_server_address_and_connection)
            }
        }
    }

    fun update(remove: Boolean, selectedServer: String = server) {
        if (busy) return
        val secrets = store ?: return
        if (!ConnectionInput.validServer(selectedServer)) {
            message = nativeMessage(R.string.enter_a_connection_name_without_whitespace)
            return
        }
        if (!remove && !ConnectionInput.validToken(token)) {
            message = nativeMessage(R.string.enter_a_token_without_whitespace_or_the)
            return
        }
        val url = if (remove) null else try {
            ConnectionInput.canonicalEndpoint(endpoint)
        } catch (_: IllegalArgumentException) {
            message = nativeMessage(R.string.enter_a_valid_https_server_address_before)
            return
        }
        val name = selectedServer
        val value = if (remove) null else token
        token = ""
        busy = true
        message = null
        scope.launch {
            try {
                withContext(Dispatchers.IO) {
                    if (remove) secrets.removeToken(name) else secrets.setToken(name, url, value)
                }
                saved = !remove
                savedForEndpoint = !remove
                message = if (remove) nativeMessage(R.string.manual_token_removed_for_value, name) else nativeMessage(R.string.token_saved)
            } catch (error: kotlinx.coroutines.CancellationException) {
                throw error
            } catch (_: Exception) {
                saved = null
                message = nativeMessage(R.string.could_not_update_connection)
            } finally {
                busy = false
                refreshStatus++
            }
        }
    }

    removeTokenFor?.let { name ->
        AlertDialog(
            onDismissRequest = { removeTokenFor = null },
            title = { Text(nativeString(R.string.remove_manual_token)) },
            text = { Text(nativeString(R.string.remove_the_manual_bearer_token_stored_on, name)) },
            confirmButton = {
                TextButton(enabled = !busy && store != null, colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error), onClick = {
                    removeTokenFor = null
                    update(true, name)
                }) { Text(nativeString(R.string.remove_token)) }
            },
            dismissButton = { TextButton(onClick = { removeTokenFor = null }) { Text(nativeString(R.string.keep_token)) } },
        )
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        ScreenHeader(
            title = nativeString(R.string.connections_dc273),
            onBack = { token = ""; onBack() },
            subtitle = nativeString(R.string.connect_to_the_services_your_flows_use),
        )
        ContentCard {
            SectionHeading(nativeString(R.string.server))
            Text(nativeString(R.string.use_the_connection_name_from_your_flow), style = MaterialTheme.typography.bodyMedium)
            OutlinedTextField(
                value = server,
                textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Ltr),
                onValueChange = {
                    server = it; token = ""; message = null
                    saved = null; savedForEndpoint = false; oauthStatus = nativeMessage(R.string.checking_connection_input)
                },
                label = { Text(nativeString(R.string.connection_name)) },
                singleLine = true,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = endpoint,
                textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Ltr),
                onValueChange = {
                    endpoint = it; message = null
                    saved = null; savedForEndpoint = false; oauthStatus = nativeMessage(R.string.checking_connection_input)
                },
                label = { Text(nativeString(R.string.server_address)) },
                isError = endpointError != null,
                supportingText = { Text(endpointError ?: nativeString(R.string.use_the_https_address_of_the_mcp)) },
                singleLine = true,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            )
        }
        ContentCard {
            SectionHeading(nativeString(R.string.browser_sign_in))
            Text(nativeString(R.string.sign_in_through_your_browser_to_authorize), style = MaterialTheme.typography.bodyMedium)
            StatusPanel(oauthStatus.text(), modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
            PrimaryAction(nativeString(R.string.sign_in_with_browser), onClick = signIn@{
                val client = oauth ?: return@signIn
                if (!ConnectionInput.validServer(server)) {
                    message = nativeMessage(R.string.enter_a_connection_name_without_whitespace)
                    return@signIn
                }
                val name = server
                val url = endpoint
                busy = true
                message = null
                scope.launch {
                    try {
                        client.signIn(name, url)
                    } catch (error: kotlinx.coroutines.CancellationException) {
                        throw error
                    } catch (failure: OAuthProblemException) {
                        message = failure.problem.displayText
                    } catch (_: Exception) {
                        message = nativeMessage(R.string.could_not_start_sign_in_check_the)
                    } finally {
                        busy = false
                        refreshStatus++
                    }
                }
            }, enabled = !busy && oauth != null && endpointError == null && ConnectionInput.validServer(server))
            SecondaryAction(nativeString(R.string.sign_out_of_oauth), onClick = signOut@{
                val client = oauth ?: return@signOut
                val name = server
                busy = true
                scope.launch {
                    try {
                        withContext(Dispatchers.IO) { client.logout(name) }
                        message = nativeMessage(R.string.oauth_account_signed_out_manual_tokens_are)
                    } catch (error: kotlinx.coroutines.CancellationException) {
                        throw error
                    } catch (failure: OAuthProblemException) { message = failure.problem.displayText }
                    catch (_: Exception) { message = nativeMessage(R.string.could_not_sign_out_of_this_connection) }
                    finally {
                        busy = false
                        refreshStatus++
                    }
                }
            }, enabled = !busy && oauth != null && ConnectionInput.validServer(server))
        }
        ContentCard {
            SectionHeading(nativeString(R.string.manual_token))
            Text(nativeString(R.string.saving_a_bearer_token_switches_this_connection), style = MaterialTheme.typography.bodyMedium)
            Text(when (saved) {
                true -> if (savedForEndpoint) nativeString(R.string.saved_token_available_for_this_endpoint)
                    else nativeString(R.string.token_stored_but_inactive_for_this_endpoint)
                false -> nativeString(R.string.no_saved_token)
                null -> if (endpointError != null) nativeString(R.string.enter_a_valid_endpoint_to_check_saved)
                    else if (busy) nativeString(R.string.updating_saved_token_status)
                    else nativeString(R.string.saved_token_status_is_unavailable)
            })
            OutlinedTextField(
                value = token,
                textStyle = MaterialTheme.typography.bodyLarge.copy(textDirection = TextDirection.Ltr),
                onValueChange = { token = it; message = null },
                label = { Text(nativeString(R.string.bearer_token)) },
                supportingText = { Text(nativeString(R.string.paste_the_token_without_the_bearer_prefix)) },
                visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                singleLine = true,
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            )
            PrimaryAction(nativeString(R.string.save_token), onClick = { update(false) }, enabled = !busy && store != null && endpointError == null)
            SecondaryAction(nativeString(R.string.remove_token), onClick = { removeTokenFor = server }, destructive = true,
                enabled = !busy && store != null && ConnectionInput.validServer(server))
        }
        message?.let {
            StatusPanel(it.text(), tone = StatusTone.NEUTRAL, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
    }
}
