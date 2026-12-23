package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeString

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
import androidx.compose.ui.platform.LocalConfiguration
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
    cancelLabel: String = nativeString(R.string.back_to_draft),
    busyLabel: String = nativeString(R.string.installing_reviewed_revision),
    publication: Boolean = false,
    authoredBase: String? = null,
) {
    val candidate = remember(review) { JSONObject(review.candidateJson) }
    val prior = remember(review) { review.priorJson?.let(::JSONObject) }
    val current = candidate.getJSONObject("settings")
    val previous = prior?.getJSONObject("settings")
    val locale = LocalConfiguration.current.locales[0]
    val number = remember(locale) { NumberFormat.getNumberInstance(locale).apply { maximumFractionDigits = 2 } }
    val fields = listOf(
        "title" to nativeString(R.string.flow_name), "description" to nativeString(R.string.description), "label" to nativeString(R.string.input_label),
        "placeholder" to nativeString(R.string.input_placeholder), "before" to nativeString(R.string.instructions_before_user_input),
        "after" to nativeString(R.string.instructions_after_user_input), "ctx" to nativeString(R.string.context_tokens),
        "temperature" to nativeString(R.string.temperature), "topP" to nativeString(R.string.top_p), "maxOutputTokens" to nativeString(R.string.output_token_limit),
        "generationTimeoutS" to nativeString(R.string.generation_seconds), "timeoutS" to nativeString(R.string.run_seconds), "maxTokensTotal" to nativeString(R.string.run_token_budget),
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
        title = { Text(nativeString(R.string.review_revision)) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                contextText?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                Text(current.getString("title"), style = MaterialTheme.typography.titleMedium)
                Text(nativeString(R.string.version_value_value, review.flowVersion, review.pins.installationSha256.take(12)))
                Text(when {
                    review.alreadyInstalled -> nativeString(R.string.this_exact_revision_is_already_installed)
                    review.becomesActive -> nativeString(R.string.this_first_copy_will_become_active_in)
                    else -> nativeString(R.string.install_this_revision_for_your_next_run)
                })
                reviewedBaseSummary(prior, publication, authoredBase)?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
                SectionHeading(nativeString(R.string.model_and_permissions))
                Text(review.modelLabel, style = MaterialTheme.typography.titleMedium)
                Text(nativeString(R.string.value_if_a_model_download_is_needed, downloadSize))
                SelectionContainer {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(nativeString(R.string.model_sha_256), style = MaterialTheme.typography.labelLarge)
                        if (modelChanged) previous?.let { Text(nativeString(R.string.previous_value, it.getString("model"))) }
                        Text(current.getString("model"))
                    }
                }
                Text(nativeString(R.string.tools_none_connections_none_input_local_text))
                if (shareChanged) Text(nativeString(R.string.previous_sharing_value, sharingDescription(previousShareLimit)))
                Text(nativeString(R.string.sharing_value, sharingDescription(shareLimit)))
                SectionHeading(if (previous == null) nativeString(R.string.instructions_and_setup) else nativeString(R.string.changes_from_reviewed_base))
                val changed = fields.filter { (key, _) -> previous == null || previous.optString(key) != current.optString(key) }
                if (changed.isEmpty() && !modelChanged && !shareChanged) Text(nativeString(R.string.editable_settings_match_the_reviewed_base))
                for ((key, label) in changed) {
                    Text(label, style = MaterialTheme.typography.labelLarge)
                    SelectionContainer {
                        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            previous?.let { Text(nativeString(R.string.previous_value, it.optString(key).ifEmpty { nativeString(R.string.empty) })) }
                            Text(current.optString(key).ifEmpty { nativeString(R.string.empty) })
                        }
                    }
                }
                Text(nativeString(R.string.the_protected_user_input_binding_stays_between))
                SectionHeading(nativeString(R.string.verified_identities))
                SelectionContainer {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(nativeString(R.string.installation_value_archive_value_flow_value, review.pins.installationSha256, review.pins.archiveSha256, review.pins.flowSha256),
                            style = MaterialTheme.typography.bodySmall)
                        prior?.let { Text(nativeString(R.string.compared_installation_value, it.getString("revision")), style = MaterialTheme.typography.bodySmall) }
                    }
                }
                error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                if (busy) Text(busyLabel)
            }
        },
        confirmButton = { TextButton(enabled = !busy && error == null, onClick = onApprove) {
            Text(if (review.alreadyInstalled) nativeString(R.string.open_setup) else nativeString(R.string.install_and_open_setup))
        } },
        dismissButton = { TextButton(enabled = !busy, onClick = onCancel) { Text(cancelLabel) } },
    )
}

private fun JSONObject.shareLimit(): Long? = if (isNull("shareLimit")) null else getLong("shareLimit")

private fun sharingDescription(limit: Long?): String = if (limit == null) nativeString(R.string.off, english = "Off") else
    nativeString(R.string.receive_plain_text_up_to_value_bytes, limit, english = "Receive plain text up to %1\$s bytes and share the completed report.")

/** A publication's authored parent is lineage, and can differ from the installed
 * active revision the native review uses when that parent is absent locally. */
internal fun reviewedBaseSummary(prior: JSONObject?, publication: Boolean, authoredBase: String?): String? {
    if (prior == null) return null
    val revision = prior.getString("revision")
    val label = when {
        !publication -> nativeString(R.string.installed_comparison_base, english = "Installed comparison base")
        revision == authoredBase -> nativeString(R.string.authored_comparison_base, english = "Authored comparison base")
        else -> nativeString(R.string.active_installed_comparison, english = "Active installed comparison")
    }
    return nativeString(R.string.value_version_value_value, label, prior.getLong("version"), revision.take(12), english = "%1\$s · Version %2\$s · %3\$s")
}
