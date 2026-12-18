package com.trollm.app.ui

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
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import java.text.NumberFormat
import org.json.JSONObject
import uniffi.trollm_uniffi.PersonalBundleReview

/** A native presentation of the reader's independently verified candidate and base. */
@Composable
internal fun PersonalCandidateReviewDialog(
    review: PersonalBundleReview,
    busy: Boolean,
    error: String?,
    onApprove: () -> Unit,
    onCancel: () -> Unit,
    contextText: String? = null,
    cancelLabel: String = "Back to draft",
    busyLabel: String = "Installing reviewed revision…",
    publication: Boolean = false,
    authoredBase: String? = null,
) {
    val candidate = remember(review) { JSONObject(review.candidateJson) }
    val prior = remember(review) { review.priorJson?.let(::JSONObject) }
    val current = candidate.getJSONObject("settings")
    val previous = prior?.getJSONObject("settings")
    val number = remember { NumberFormat.getNumberInstance().apply { maximumFractionDigits = 2 } }
    val fields = listOf(
        "title" to "Flow name", "description" to "Description", "label" to "Input label",
        "placeholder" to "Input placeholder", "before" to "Instructions before user input",
        "after" to "Instructions after user input", "ctx" to "Context tokens",
        "temperature" to "Temperature", "topP" to "Top P", "maxOutputTokens" to "Output token limit",
        "generationTimeoutS" to "Generation seconds", "timeoutS" to "Run seconds", "maxTokensTotal" to "Run token budget",
    )
    val modelChanged = previous != null && previous.getString("model") != current.getString("model")
    val shareLimit = candidate.shareLimit()
    val previousShareLimit = prior?.shareLimit()
    val shareChanged = prior != null && previousShareLimit != shareLimit
    val modelBytes = review.modelSizeBytes.toDouble()
    val downloadSize = if (modelBytes >= 1_000_000_000) number.format(modelBytes / 1_000_000_000) + " GB"
        else number.format(modelBytes / 1_000_000) + " MB"
    AlertDialog(
        onDismissRequest = { if (!busy) onCancel() },
        title = { Text("Review revision") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                contextText?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                Text(current.getString("title"), style = MaterialTheme.typography.titleMedium)
                Text("Version ${review.flowVersion} · ${review.pins.installationSha256.take(12)}")
                Text(when {
                    review.alreadyInstalled -> "This exact revision is already installed."
                    review.becomesActive -> "This first copy will become active in your library."
                    else -> "Install this revision for your next run. Choose Make active in Library → Revisions if you want it to receive shared text."
                })
                reviewedBaseSummary(prior, publication, authoredBase)?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                SectionHeading("Model and permissions")
                Text(review.modelLabel, style = MaterialTheme.typography.titleMedium)
                Text("$downloadSize if a model download is needed. The phone checks the pinned file before Start.")
                SelectionContainer {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text("Model SHA-256", style = MaterialTheme.typography.labelLarge)
                        if (modelChanged) previous?.let { Text("Previous · ${it.getString("model")}") }
                        Text(current.getString("model"))
                    }
                }
                Text("Tools · None\nConnections · None\nInput · Local text")
                if (shareChanged) Text("Previous sharing · ${sharingDescription(previousShareLimit)}")
                Text("Sharing · ${sharingDescription(shareLimit)}")
                SectionHeading(if (previous == null) "Instructions and setup" else "Changes from reviewed base")
                val changed = fields.filter { (key, _) -> previous == null || previous.optString(key) != current.optString(key) }
                if (changed.isEmpty() && !modelChanged && !shareChanged) Text("Editable settings match the reviewed base.")
                for ((key, label) in changed) {
                    Text(label, style = MaterialTheme.typography.labelLarge)
                    SelectionContainer {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            previous?.let { Text("Previous · ${it.optString(key).ifEmpty { "(empty)" }}") }
                            Text(current.optString(key).ifEmpty { "(empty)" })
                        }
                    }
                }
                Text("The protected user input binding stays between the two instruction fields.")
                SectionHeading("Verified identities")
                SelectionContainer {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text("Installation ${review.pins.installationSha256}\nArchive ${review.pins.archiveSha256}\nFlow ${review.pins.flowSha256}",
                            style = MaterialTheme.typography.bodySmall)
                        prior?.let { Text("Compared installation ${it.getString("revision")}", style = MaterialTheme.typography.bodySmall) }
                    }
                }
                error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                if (busy) Text(busyLabel)
            }
        },
        confirmButton = { TextButton(enabled = !busy && error == null, onClick = onApprove) {
            Text(if (review.alreadyInstalled) "Open setup" else "Install and open setup")
        } },
        dismissButton = { TextButton(enabled = !busy, onClick = onCancel) { Text(cancelLabel) } },
    )
}

private fun JSONObject.shareLimit(): Long? = if (isNull("shareLimit")) null else getLong("shareLimit")

private fun sharingDescription(limit: Long?): String = if (limit == null) "Off" else
    "Receive plain text up to $limit bytes and share the completed report."

/** A publication's authored parent is lineage, and can differ from the installed
 * active revision the native review uses when that parent is absent locally. */
internal fun reviewedBaseSummary(prior: JSONObject?, publication: Boolean, authoredBase: String?): String? {
    if (prior == null) return null
    val revision = prior.getString("revision")
    val label = when {
        !publication -> "Installed comparison base"
        revision == authoredBase -> "Authored comparison base"
        else -> "Active installed comparison"
    }
    return "$label · Version ${prior.getLong("version")} · ${revision.take(12)}"
}
