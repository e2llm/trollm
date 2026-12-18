package com.trollm.app.ui

import android.content.ClipData
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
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
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.trollm.app.BuildConfig
import com.trollm.app.EmbeddedBuildIdentity
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
internal fun AboutTrollmDialog(onDismiss: () -> Unit) {
    val clipboard = LocalClipboard.current
    val scope = rememberCoroutineScope()
    val context = LocalContext.current.applicationContext
    val revision = BuildConfig.SOURCE_REVISION.takeIf { it.matches(Regex("[a-f0-9]{40}")) }
    val type = when {
        BuildConfig.DIAGNOSTIC -> "Diagnostics · ${BuildConfig.BUILD_TYPE}"
        "-preview." in BuildConfig.VERSION_NAME -> "Handset preview"
        BuildConfig.BUILD_TYPE == "release" -> "Release build"
        else -> "${BuildConfig.BUILD_TYPE.replaceFirstChar { it.uppercase() }} build"
    }
    var embedded by remember { mutableStateOf<EmbeddedBuildIdentity?>(null) }
    var reading by remember { mutableStateOf(true) }
    LaunchedEffect(context) {
        embedded = withContext(Dispatchers.IO) { EmbeddedBuildIdentity.read(context) }
        reading = false
    }
    val editor = embedded?.editorRevision ?: "Unknown"
    val perfetto = embedded?.perfettoRevision ?: "Unknown"

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("About trollm") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(BuildConfig.VERSION_NAME, style = MaterialTheme.typography.headlineMedium)
                Text("Update code ${BuildConfig.VERSION_CODE} · $type")
                Text("Source revision")
                SelectionContainer { Text(revision?.take(12) ?: "Unknown") }
                if (reading) {
                    Text("Reading embedded tool versions…")
                } else {
                    Text("Embedded editor revision")
                    SelectionContainer { Text(editor.take(12)) }
                    Text("Perfetto · $perfetto")
                }
                Text("Local flow editing, running and measurement inspection on Android.", style = MaterialTheme.typography.bodyMedium)
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        dismissButton = { TextButton(enabled = !reading, onClick = {
            scope.launch {
                clipboard.setClipEntry(ClipEntry(ClipData.newPlainText("trollm build",
                    "trollm ${BuildConfig.VERSION_NAME}\nUpdate code ${BuildConfig.VERSION_CODE}\n$type\n" +
                        "Source revision ${revision ?: "Unknown"}\nEmbedded editor revision $editor\nPerfetto $perfetto")))
            }
        }) { Text("Copy build details") } },
    )
}
