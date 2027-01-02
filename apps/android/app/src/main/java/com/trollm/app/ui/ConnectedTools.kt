package com.trollm.app.ui

import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.dp
import com.trollm.app.R
import com.trollm.app.nativeString
import java.net.URI
import java.text.DateFormat
import java.util.Date
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal data class ToolComparison(
    val name: String,
    val visible: Boolean?,
    val changed: Boolean,
    val invalid: Boolean,
    val review: Boolean,
    val arguments: List<String>,
    val headers: List<String>,
    val hints: List<String>,
)

internal data class ToolCheckReport(
    @StringRes val status: Int,
    @StringRes val issue: Int?,
    val checkedAt: Long,
    val protocol: String?,
    val tools: List<ToolComparison>,
)

internal fun parseToolCheck(raw: String): ToolCheckReport {
    val root = JSONObject(raw)
    val status = when (root.getString("status")) {
        "ready" -> R.string.tool_check_ready
        "attention" -> R.string.tool_check_attention
        "unavailable" -> R.string.tool_check_unavailable
        else -> error("Unknown tool check status")
    }
    val issue = if (root.isNull("issue")) null else when (root.getString("issue")) {
        "login" -> R.string.tool_check_login
        "protocol" -> R.string.tool_check_protocol
        "capability" -> R.string.tool_check_capability
        "unused" -> R.string.tool_check_unused
        "disabled" -> R.string.remote_tools_off
        else -> R.string.tool_check_incomplete
    }
    val protocol = when {
        !root.isNull("protocol") -> root.getString("protocol")
        issue == R.string.tool_check_protocol && !root.isNull("expectedProtocol") -> root.getString("expectedProtocol")
        else -> null
    }
    val rows = root.getJSONArray("tools")
    val tools = List(rows.length()) { index ->
        val tool = rows.getJSONObject(index)
        fun names(key: String) = tool.getJSONArray(key).let { items -> List(items.length()) { items.getString(it) } }
        val hints = tool.getJSONObject("hints")
        ToolComparison(
            tool.getString("name"),
            if (tool.isNull("visible")) null else tool.getBoolean("visible"),
            tool.getBoolean("changed"), tool.getBoolean("invalid"), tool.getBoolean("review"),
            names("arguments"), names("headers"),
            hints.keys().asSequence().sorted().map { key -> "$key=${hints.getBoolean(key)}" }.toList(),
        )
    }
    return ToolCheckReport(status, issue, root.getLong("checkedAt"), protocol, tools)
}

/** The label identifies the service without echoing a private path or query. */
internal fun checkService(endpoint: String): String {
    val uri = URI(endpoint)
    require(uri.scheme.equals("https", ignoreCase = true) && uri.rawUserInfo == null && uri.host != null)
    return "https://${uri.rawAuthority}"
}

@Composable
internal fun ConnectedTools(endpoint: String, enabled: Boolean, check: () -> String) {
    val service = remember(endpoint) { runCatching { checkService(endpoint) }.getOrNull() } ?: return
    val scope = rememberCoroutineScope()
    var report by remember { mutableStateOf<ToolCheckReport?>(null) }
    var checking by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(nativeString(R.string.tool_check_explain, service), style = MaterialTheme.typography.bodyMedium)
        SecondaryAction(
            label = nativeString(R.string.tool_check_action),
            enabled = enabled && !checking,
            onClick = {
                if (!checking) {
                    checking = true
                    failed = false
                    report = null
                    scope.launch {
                        try {
                            report = withContext(Dispatchers.IO) { parseToolCheck(check()) }
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (_: Exception) {
                            failed = true
                        } finally {
                            checking = false
                        }
                    }
                }
            },
        )
        Column(
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (checking) Text(nativeString(R.string.tool_check_checking))
            if (failed) {
                Text(nativeString(R.string.tool_check_unavailable))
                Text(nativeString(R.string.tool_check_incomplete))
            }
            report?.let { result ->
                Text(nativeString(result.status), style = MaterialTheme.typography.titleSmall)
                Text(nativeString(R.string.tool_check_when, DateFormat.getDateTimeInstance().format(Date(result.checkedAt))))
                result.issue?.let { Text(nativeString(it)) }
                result.protocol?.let { TechnicalValue("MCP $it") }
                result.tools.forEach { tool ->
                    TechnicalValue(tool.name)
                    tool.visible?.let { Text(nativeString(if (it) R.string.tool_check_visible else R.string.tool_check_missing)) }
                    if (tool.changed) Text(nativeString(R.string.tool_check_changed))
                    if (tool.invalid) Text(nativeString(R.string.tool_check_invalid))
                    if (tool.arguments.isNotEmpty()) {
                        Text(nativeString(R.string.tool_check_arguments))
                        tool.arguments.forEach { TechnicalValue(it) }
                    }
                    if (tool.headers.isNotEmpty()) {
                        Text(nativeString(R.string.tool_check_headers))
                        tool.headers.forEach { TechnicalValue(it) }
                    }
                    if (tool.review) Text(nativeString(R.string.tool_check_review))
                    if (tool.hints.isNotEmpty()) {
                        Text(nativeString(R.string.tool_check_hints))
                        TechnicalValue(tool.hints.joinToString(" · "))
                    }
                }
            }
        }
    }
}

@Composable
private fun TechnicalValue(value: String) {
    Text(value, style = MaterialTheme.typography.bodyMedium.copy(textDirection = TextDirection.Ltr))
}
