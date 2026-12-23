package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeString
import com.trollm.app.NativeMessage
import com.trollm.app.nativeMessage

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
        BuildConfig.DIAGNOSTIC -> nativeMessage(R.string.diagnostics_value, BuildConfig.BUILD_TYPE, english = "Diagnostics · %1\$s")
        "-preview." in BuildConfig.VERSION_NAME -> nativeMessage(R.string.handset_preview, english = "Handset preview")
        BuildConfig.BUILD_TYPE == "release" -> nativeMessage(R.string.release_build, english = "Release build")
        else -> nativeMessage(R.string.value_build, BuildConfig.BUILD_TYPE.replaceFirstChar { it.uppercase() }, english = "%1\$s build")
    }
    var embedded by remember { mutableStateOf<EmbeddedBuildIdentity?>(null) }
    var reading by remember { mutableStateOf(true) }
    LaunchedEffect(context) {
        embedded = withContext(Dispatchers.IO) { EmbeddedBuildIdentity.read(context) }
        reading = false
    }
    val editor = embedded?.editorRevision
    val perfetto = embedded?.perfettoRevision

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(nativeString(R.string.about_trollm)) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(BuildConfig.VERSION_NAME, style = MaterialTheme.typography.headlineMedium)
                Text(nativeString(R.string.update_code_value_value, BuildConfig.VERSION_CODE, type.text()))
                Text(nativeString(R.string.source_revision))
                SelectionContainer { Text(revision?.take(12) ?: nativeString(R.string.unknown)) }
                if (reading) {
                    Text(nativeString(R.string.reading_embedded_tool_versions))
                } else {
                    Text(nativeString(R.string.embedded_editor_revision))
                    SelectionContainer { Text(editor?.take(12) ?: nativeString(R.string.unknown)) }
                    Text(nativeString(R.string.perfetto_value, perfetto ?: nativeString(R.string.unknown)))
                }
                Text(nativeString(R.string.local_flow_editing_running_and_measurement_inspection), style = MaterialTheme.typography.bodyMedium)
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text(nativeString(R.string.close)) } },
        dismissButton = { TextButton(enabled = !reading, onClick = {
            scope.launch {
                clipboard.setClipEntry(ClipEntry(ClipData.newPlainText(nativeString(R.string.trollm_build),
                    buildDetailsText(BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE, type, revision, embedded))))
            }
        }) { Text(nativeString(R.string.copy_build_details)) } },
    )
}

/** Preserve the same build identifiers and technical labels for a copied support receipt. */
internal fun buildDetailsText(version: String, code: Int, type: NativeMessage, revision: String?, embedded: EmbeddedBuildIdentity?): String =
    "trollm $version\nUpdate code $code\n${type.englishText()}\n" +
        "Source revision ${revision ?: "Unknown"}\nEmbedded editor revision ${embedded?.editorRevision ?: "Unknown"}\n" +
        "Perfetto ${embedded?.perfettoRevision ?: "Unknown"}"
