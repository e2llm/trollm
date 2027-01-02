package com.trollm.app.ui

import android.content.Intent
import android.net.Uri
import android.provider.Settings
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.dp
import com.trollm.app.BENCH_COMPARE_URL
import com.trollm.app.BENCH_HOST
import com.trollm.app.BENCH_INVITE_URL
import com.trollm.app.BENCH_MANAGE_URL
import com.trollm.app.BenchAction
import com.trollm.app.BenchController
import com.trollm.app.BenchIssue
import com.trollm.app.BenchRight
import com.trollm.app.BenchScreenState
import com.trollm.app.BenchmarkOutcome
import com.trollm.app.R
import com.trollm.app.SummaryBenchmarkCampaign
import com.trollm.app.SummaryBenchmarkDevice
import com.trollm.app.compareBenchmarks
import com.trollm.app.nativeString
import com.trollm.app.openBenchBrowser

@Composable
internal fun BenchmarkDeviceDetails(device: SummaryBenchmarkDevice) {
    val unknown = stringResource(R.string.unknown)
    Text(stringResource(R.string.benchmark_hardware), style = MaterialTheme.typography.titleSmall)
    Text(nativeString(R.string.benchmark_device_summary, device.androidApi, device.abi, device.ramMiB?.toString() ?: unknown))
    val hardware = device.hardware
    if (hardware == null) {
        Text(stringResource(R.string.benchmark_legacy_device))
    } else {
        Text(nativeString(R.string.benchmark_manufacturer, hardware.manufacturer ?: unknown))
        Text(nativeString(R.string.benchmark_model, hardware.model ?: unknown))
        Text(nativeString(R.string.benchmark_chip_manufacturer, hardware.socManufacturer ?: unknown))
        Text(nativeString(R.string.benchmark_chip_model, hardware.socModel ?: unknown))
    }
}

/** Display the actual UTF-8 request in bounded rows. Avoid laying out a
 * multi-megabyte Text node and never split a surrogate pair across rows. */
internal fun measurementRows(text: String): List<String> = buildList {
    var start = 0
    while (start < text.length) {
        var end = minOf(start + 512, text.length)
        if (text[end - 1].isHighSurrogate() && end < text.length) end--
        add(text.substring(start, end))
        start = end
    }
}

@Composable
internal fun BenchContributionScreen(
    state: BenchScreenState,
    controller: BenchController,
    history: List<SummaryBenchmarkCampaign>,
) {
    val context = LocalContext.current
    val review = state.review
    val campaign = review?.campaign
    val account = state.account
    val transfer = state.transfer
    val receipt = transfer?.receipt
    var exact by rememberSaveable(review?.selection?.sha256) { mutableStateOf(false) }
    var compare by rememberSaveable(campaign?.id) { mutableStateOf(false) }
    var browserMissing by remember { mutableStateOf(false) }
    var settingsMissing by remember(state.issue) { mutableStateOf(false) }
    val scroll = rememberLazyListState()
    val rows = remember(review, exact) { if (review != null && exact) measurementRows(review.exactJson) else emptyList() }
    fun open(url: String) {
        browserMissing = runCatching { openBenchBrowser(context, url) }.isFailure
    }
    BackHandler { if (!state.busy) controller.close() }
    LaunchedEffect(state.issue, state.wrongAccount, browserMissing, receipt, state.action) {
        if (state.issue != null || state.wrongAccount || browserMissing || receipt != null || state.busy) scroll.scrollToItem(0)
    }
    LazyColumn(state = scroll, modifier = Modifier.fillMaxSize().padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        item {
            ScreenHeader(stringResource(if (campaign == null) R.string.benchmark_access else R.string.benchmark_compare_contribute),
                onBack = { if (!state.busy) controller.close() })
            val notice = when {
                browserMissing -> R.string.benchmark_no_browser
                state.action == BenchAction.SEND -> R.string.benchmark_sending
                state.action == BenchAction.RECEIPT -> R.string.benchmark_receipt_checking
                state.action == BenchAction.SIGN_IN -> R.string.benchmark_access_working
                state.wrongAccount -> R.string.benchmark_wrong_account
                state.issue != null -> state.issue.label()
                state.waitingForBrowser -> R.string.benchmark_auth_pending
                transfer?.pending != null -> R.string.benchmark_receipt_unknown
                else -> null
            }
            notice?.let {
                Text(stringResource(it), Modifier.semantics { liveRegion = LiveRegionMode.Polite }.padding(vertical = 8.dp))
            }
            if (notice == R.string.benchmark_no_links) {
                Text(stringResource(R.string.benchmark_link_help))
                SecondaryAction(stringResource(R.string.benchmark_link_settings), {
                    val address = Uri.fromParts("package", context.packageName, null)
                    settingsMissing = runCatching {
                        context.startActivity(Intent(Settings.ACTION_APP_OPEN_BY_DEFAULT_SETTINGS, address))
                    }.isFailure
                })
                if (settingsMissing) Text(stringResource(R.string.benchmark_link_settings_missing))
            }
            if (receipt != null && !state.wrongAccount) {
                Text(nativeString(R.string.benchmark_receipt, receipt.revision, receipt.id),
                    Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                if (receipt.sha256 != review?.selection?.sha256) Text(stringResource(R.string.benchmark_receipt_earlier))
            }
        }
        if (campaign != null) {
            item {
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        SectionHeading(campaignLabel(campaign))
                        Text(stringResource(R.string.benchmark_counts,
                            campaign.attempts.count { it.outcome == BenchmarkOutcome.COMPLETED },
                            campaign.attempts.count { it.outcome == BenchmarkOutcome.TIMEOUT },
                            campaign.attempts.count { it.outcome == BenchmarkOutcome.FAILED }))
                        Text(stringResource(R.string.benchmark_interrupted_counts,
                            campaign.attempts.count { it.outcome == BenchmarkOutcome.BLOCKED },
                            campaign.attempts.count { it.outcome == BenchmarkOutcome.INTERRUPTED }))
                        BenchmarkDeviceDetails(campaign.device)
                    }
                }
            }
            item {
                Text(stringResource(R.string.benchmark_guest))
                if (history.any { it.id != campaign.id }) {
                    DisclosureRow(stringResource(R.string.benchmark_local_comparison), compare) { compare = !compare }
                }
            }
            if (compare) items(history.filter { it.id != campaign.id }, key = { it.id }) { other ->
                val paired = remember(campaign, other) { compareBenchmarks(campaign, other) }
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(campaignLabel(other), style = MaterialTheme.typography.titleSmall)
                        Text(stringResource(R.string.benchmark_paired_calls, paired.matches))
                        if (paired.matches > 0) {
                            Text(nativeString(R.string.benchmark_paired_total, campaign.id.take(8), paired.selectedMs))
                            Text(nativeString(R.string.benchmark_paired_total, other.id.take(8), paired.otherMs))
                        }
                    }
                }
            }
            item {
                SecondaryAction(stringResource(R.string.benchmark_camp_open), { open(BENCH_COMPARE_URL) }, enabled = !state.busy)
                DisclosureRow(stringResource(R.string.benchmark_review_body), exact) { exact = !exact }
            }
            if (exact) items(rows) { row ->
                SelectionContainer {
                    Text(row, style = MaterialTheme.typography.bodySmall.copy(
                        fontFamily = FontFamily.Monospace, textDirection = TextDirection.Ltr))
                }
            }
        }
        item {
            Column(Modifier.padding(bottom = 16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                SectionHeading(stringResource(R.string.benchmark_contribution))
                Text(stringResource(R.string.benchmark_access_note))
                Text(stringResource(R.string.benchmark_privacy))
                Text(stringResource(R.string.benchmark_retention))
                if (account != null) {
                    Text(nativeString(R.string.benchmark_account, account.email), style = MaterialTheme.typography.titleMedium)
                    if (account.right != BenchRight.GRANTED || campaign == null) Text(stringResource(when (account.right) {
                        BenchRight.GRANTED -> R.string.benchmark_access_granted
                        BenchRight.NEEDED -> R.string.benchmark_access_needed
                        BenchRight.PENDING -> R.string.benchmark_access_waiting
                        BenchRight.EXPIRED -> R.string.benchmark_access_expired
                        BenchRight.PAUSED -> R.string.benchmark_access_paused
                    }))
                    if (state.canCheckReceipt) {
                        val label = stringResource(R.string.benchmark_receipt_check)
                        if (transfer?.pending != null || receipt?.dueForCheck(System.currentTimeMillis()) == true) {
                            PrimaryAction(label, controller::reconcile)
                        } else {
                            SecondaryAction(label, controller::reconcile)
                        }
                    }
                    if (state.canSend && !browserMissing) {
                        Text(nativeString(R.string.benchmark_send_destination, account.email, BENCH_HOST))
                        PrimaryAction(stringResource(R.string.benchmark_send_private), controller::send)
                    }
                }
                SecondaryAction(stringResource(if (account == null) R.string.sign_in_with_browser else R.string.benchmark_change_account),
                    { browserMissing = false; controller.signIn(context) }, enabled = !state.busy)
                if (account?.right != BenchRight.GRANTED) {
                    SecondaryAction(stringResource(R.string.benchmark_camp_access), { open(BENCH_INVITE_URL) }, enabled = !state.busy)
                }
                SecondaryAction(stringResource(R.string.benchmark_camp_manage), { open(BENCH_MANAGE_URL) }, enabled = !state.busy)
                SecondaryAction(stringResource(if (campaign != null && transfer == null) R.string.benchmark_keep_local
                    else R.string.benchmark_back), controller::close, enabled = !state.busy)
            }
        }
    }
}

private fun BenchIssue.label() = when (this) {
    BenchIssue.AUTH -> R.string.benchmark_auth_error
    BenchIssue.NO_LINK -> R.string.benchmark_no_links
    BenchIssue.NO_BROWSER -> R.string.benchmark_no_browser
    BenchIssue.STORAGE -> R.string.benchmark_auth_storage_error
    BenchIssue.CHANGED -> R.string.benchmark_updated_campaign
    BenchIssue.NETWORK -> R.string.benchmark_network_error
    BenchIssue.WRONG_ACCOUNT -> R.string.benchmark_wrong_account
    BenchIssue.REJECTED -> R.string.benchmark_review_error
    BenchIssue.UNCONFIRMED -> R.string.benchmark_receipt_unknown
    BenchIssue.MISSING -> R.string.benchmark_receipt_missing
}
