package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage
import com.trollm.app.nativeString

import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import com.trollm.app.MoraySource
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.runInterruptible
import org.json.JSONObject
import uniffi.trollm_uniffi.TrollmRuntime

/** Native observations enter durable custody before any explicit network send. */
@Composable
fun SourceRunReportPanel(runtime: TrollmRuntime, runId: String, eligible: Boolean) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var source by remember(runId) { mutableStateOf(false) }
    var saved by remember(runId) { mutableStateOf<JSONObject?>(null) }
    var busy by remember(runId) { mutableStateOf(false) }
    var problem by remember(runId) { mutableStateOf<NativeMessage?>(null) }
    LaunchedEffect(runId) {
        try {
            source = withContext(Dispatchers.IO) { runtime.isSourceRun(runId) }
            if (source) saved = withContext(Dispatchers.IO) { MoraySource.reports(context, runtime).retained(runId) }
        } catch (cancelled: CancellationException) { throw cancelled }
        catch (_: Exception) { problem = nativeMessage(R.string.retained_source_report_state_could_not_be) }
    }
    if (!source) { problem?.let { Text(it.text()) }; return }
    ContentCard {
        SectionHeading(nativeString(R.string.moray_native_report))
        Text(nativeString(R.string.reports_retain_inactive_native_progress_including_interrupte))
        saved?.let {
            Text(nativeString(R.string.report_value, it.getString("reportId")))
            Text(if (it.has("receipt")) nativeString(R.string.delivery_acknowledged_as_device_reported) else nativeString(R.string.retained_locally_delivery_not_confirmed))
        }
        SecondaryAction(nativeString(R.string.retain_native_observations), enabled = eligible && !busy, onClick = {
            busy = true; problem = null
            scope.launch {
                try { saved = withContext(Dispatchers.IO) { MoraySource.reports(context, runtime).retain(runId) } }
                catch (cancelled: CancellationException) { throw cancelled }
                catch (_: Exception) { problem = nativeMessage(R.string.native_report_could_not_be_retained_execution) }
                finally { busy = false }
            }
        })
        SecondaryAction(nativeString(R.string.send_or_retry_retained_report), enabled = saved != null && saved?.has("receipt") == false && !busy, onClick = {
            busy = true; problem = null
            scope.launch {
                try { saved = runInterruptible(Dispatchers.IO) { MoraySource.reports(context, runtime).send(runId) } }
                catch (cancelled: CancellationException) { throw cancelled }
                catch (_: Exception) { problem = nativeMessage(R.string.report_delivery_not_confirmed_retry_sends_the) }
                finally { busy = false }
            }
        })
        problem?.let { Text(it.text()) }
    }
}
