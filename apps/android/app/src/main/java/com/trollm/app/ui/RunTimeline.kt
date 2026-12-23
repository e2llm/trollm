package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeDisplayLocale
import com.trollm.app.nativeString

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.trollm.app.catchingOperation
import java.text.NumberFormat
import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

internal data class TimelineSlice(
    val title: String, val group: String, val offset: Long, val duration: Long,
    val attempt: Long?, val tokens: Long?,
)

internal data class WorkerTimeline(
    val segment: Int, val start: Long, val displayStart: Long, val observed: Long,
    val footer: Boolean, val firstToken: Long?, val warnings: List<String>,
    val intervals: Long, val spans: List<TimelineSlice>, val readings: List<String>,
) {
    fun ordered(longestFirst: Boolean): List<TimelineSlice> = if (longestFirst) {
        spans.sortedWith(compareByDescending<TimelineSlice> { it.group == "node" }.thenByDescending { it.duration })
    } else spans.sortedBy { it.offset }
}

internal fun elapsed(ns: Long, locale: Locale = nativeDisplayLocale()): String {
    val format = NumberFormat.getNumberInstance(locale).apply { maximumFractionDigits = 3 }
    return when {
        ns >= 1_000_000_000 -> format.format(ns / 1e9) + " s"
        ns >= 1_000_000 -> format.format(ns / 1e6) + " ms"
        ns >= 1_000 -> format.format(ns / 1e3) + " µs"
        else -> "$ns ns"
    }
}

private fun JSONObject.optionalLong(key: String) = if (isNull(key)) null else getLong(key)
private fun JSONArray.rows() = List(length()) { getJSONObject(it) }

private fun timelineMetricName(key: String): String = when (key) {
    "battery_temperature" -> nativeString(R.string.battery_temperature, english = "Battery temperature")
    "battery_voltage" -> nativeString(R.string.battery_voltage, english = "Battery voltage")
    "battery_current" -> nativeString(R.string.battery_current_negative_discharging, english = "Battery current (negative = discharging)")
    "battery_charge" -> nativeString(R.string.timeline_battery_charge, english = "Battery charge")
    "battery_energy" -> nativeString(R.string.timeline_battery_energy, english = "Remaining battery energy")
    "battery_charging" -> nativeString(R.string.timeline_battery_charging, english = "Battery charging")
    "battery_plugged" -> nativeString(R.string.timeline_battery_plugged, english = "Device plugged in")
    "thermal_status" -> nativeString(R.string.thermal_status, english = "Thermal status")
    "thermal_headroom" -> nativeString(R.string.thermal_headroom_1_severe_throttling, english = "Thermal headroom (1 = severe throttling)")
    "process_pss" -> nativeString(R.string.timeline_process_pss, english = "Process PSS")
    "process_peak_rss" -> nativeString(R.string.process_lifetime_peak_rss, english = "Process lifetime peak RSS")
    "process_cpu_time" -> nativeString(R.string.app_process_cpu_time, english = "App process CPU time")
    "memory_available" -> nativeString(R.string.timeline_available_memory, english = "Available system memory")
    "linux_process_rss" -> nativeString(R.string.timeline_process_rss, english = "Process RSS")
    "linux_process_peak_rss" -> nativeString(R.string.process_lifetime_peak_rss, english = "Process lifetime peak RSS")
    "linux_memory_available" -> nativeString(R.string.timeline_available_memory, english = "Available system memory")
    else -> key
}

internal fun readTimelines(text: String, locale: Locale = nativeDisplayLocale()): List<WorkerTimeline> =
    JSONArray(text).rows().map { worker ->
        val spans = worker.getJSONArray("spans").rows().map { item ->
            TimelineSlice(
                item.getString("title"), item.getString("group"), item.getLong("offsetNs"),
                item.getLong("durationNs"), item.optionalLong("attempt"), item.optionalLong("tokensOut"),
            )
        }
        val footer = worker.getBoolean("footer")
        val warnings = buildList {
            if (!footer) add(nativeString(R.string.interrupted_capture_the_end_time_and_final, english = "Interrupted capture. The end time and final loss counts are unknown."))
            if (worker.getBoolean("separateClock")) add(nativeString(R.string.different_or_unknown_boot_clock_the_gap, english = "Different or unknown boot clock. The gap to the previous worker is unknown."))
            if (worker.getBoolean("legacy")) add(nativeString(R.string.older_recording_some_model_phases_may_be, english = "Older recording. Some model phases may be missing."))
            val events = worker.getLong("droppedEvents")
            val polls = worker.getLong("droppedPolls")
            val gaps = worker.getLong("longPollGaps")
            val incomplete = worker.getLong("incomplete")
            if (events > 0 || polls > 0) add(nativeString(R.string.known_losses_value_events_and_value_hardware, events, polls, english = "Known losses · %1\$s events and %2\$s hardware polls"))
            if (gaps > 0) add(nativeString(R.string.long_gaps_between_hardware_polls_value, gaps, english = "Long gaps between hardware polls · %1\$s"))
            if (incomplete > 0) add(nativeString(R.string.intervals_with_a_missing_start_or_end, incomplete, english = "Intervals with a missing start or end · %1\$s"))
            for (entry in worker.getJSONArray("unfinished").rows()) {
                add(nativeString(R.string.timeline_missing_end, entry.getString("title"), elapsed(entry.getLong("offsetNs"), locale), english = "%1\$s started at +%2\$s · end unknown"))
            }
        }
        val readings = worker.getJSONObject("readings")
        val format = NumberFormat.getNumberInstance(locale).apply { maximumFractionDigits = 3 }
        val ranges = readings.keys().asSequence().sorted().map { key ->
            val item = readings.getJSONObject(key)
            val metric = timelineMetricName(key)
            val (scale, unit) = when (val u = item.getString("unit")) {
                "0.1 degC" -> 0.1 to "°C"
                "KiB" -> 1.0 / 1024 to "MiB"
                "bytes" -> 1.0 / 1048576 to "MiB"
                "uA" -> 0.001 to "mA"
                else -> 1.0 to u
            }
            val low = format.format(item.getDouble("minimum") * scale)
            val high = format.format(item.getDouble("maximum") * scale)
            val range = if (low == high) low else nativeString(R.string.value_to_value, low, high, english = "%1\$s to %2\$s")
            val peak = elapsed(item.getLong("peakAtNs"), locale)
            nativeString(R.string.timeline_sensor_peak, metric, range, unit, peak, item.getLong("count"), english = "%1\$s · %2\$s %3\$s · peak at +%4\$s · %5\$s sampled")
        }.toList()
        WorkerTimeline(
            worker.getInt("clockSegment"), worker.getLong("startedNs"), worker.getLong("displayStartNs"),
            worker.getLong("observedNs"), footer, worker.optionalLong("firstTokenNs"), warnings,
            worker.getLong("intervals"), spans, ranges,
        )
    }.also { require(it.isNotEmpty()) }

@Composable
internal fun TimelineButton(id: String, enabled: Boolean, load: () -> String) {
    var opened by rememberSaveable(id) { mutableStateOf(false) }
    SecondaryAction(nativeString(R.string.view_timeline), enabled = enabled, onClick = { opened = true })
    if (!opened) return
    var raw by remember(id) { mutableStateOf<String?>(null) }
    var failed by remember(id) { mutableStateOf(false) }
    val locale = LocalConfiguration.current.locales[0]
    LaunchedEffect(id) {
        val read = withContext(Dispatchers.IO) { catchingOperation { load() } }
        raw = read.getOrNull()
        failed = read.isFailure
    }
    // A display-language switch reformats the same captured worker data.
    var result by remember(id) { mutableStateOf<List<WorkerTimeline>?>(null) }
    var parseFailed by remember(id) { mutableStateOf(false) }
    LaunchedEffect(raw, locale) {
        val text = raw ?: return@LaunchedEffect
        val parsed = withContext(Dispatchers.IO) { catchingOperation { readTimelines(text, locale) } }
        result = parsed.getOrNull()
        parseFailed = parsed.isFailure
    }
    Dialog(onDismissRequest = { opened = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.safeDrawingPadding().padding(horizontal = 16.dp)) {
                ScreenHeader(title = nativeString(R.string.run_timeline), onBack = { opened = false })
                when {
                    failed || parseFailed -> Text(nativeString(R.string.could_not_read_the_timeline_close_this))
                    result == null -> Text(nativeString(R.string.reading_measurements_on_this_device))
                    else -> TimelineContents(id, checkNotNull(result))
                }
            }
        }
    }
}

@Composable
private fun TimelineContents(id: String, workers: List<WorkerTimeline>) {
    var index by rememberSaveable(id) { mutableStateOf(0) }
    val worker = workers[index.coerceIn(workers.indices)]
    var longest by rememberSaveable(id) { mutableStateOf(true) }
    var selected by rememberSaveable(id, index, longest) { mutableStateOf<Int?>(null) }
    val spans = remember(worker, longest) { worker.ordered(longest) }
    val list = rememberLazyListState()
    val scope = rememberCoroutineScope()
    if (workers.size > 1) Row(
        modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        workers.indices.forEach { n ->
            FilterChip(selected = index == n, onClick = {
                if (index != n) {
                    index = n
                    scope.launch { list.scrollToItem(0) }
                }
            }, label = { Text(nativeString(R.string.timeline_worker, n + 1)) })
        }
    }
    LazyColumn(Modifier.fillMaxWidth(), state = list, verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            ContentCard {
                SectionHeading(if (worker.footer) nativeString(R.string.recorded_time) else nativeString(R.string.observed_at_least))
                Text(elapsed(worker.observed), style = MaterialTheme.typography.headlineMedium)
                worker.firstToken?.let { Text(nativeString(R.string.timeline_first_token, elapsed(it))) }
                Text(nativeString(R.string.timeline_clock_segment, worker.segment))
                if (index > 0 && worker.segment == workers[index - 1].segment) {
                    val previous = workers[index - 1]
                    val delta = worker.displayStart - previous.displayStart - previous.observed
                    if (previous.footer) Text(if (delta < 0) nativeString(R.string.timeline_overlap, elapsed(-delta))
                        else nativeString(R.string.timeline_gap, elapsed(delta)))
                }
                worker.warnings.forEach { Text(it, color = MaterialTheme.colorScheme.error) }
            }
        }
        item {
            var expanded by rememberSaveable(index) { mutableStateOf(false) }
            DisclosureRow(nativeString(R.string.hardware_readings), expanded) { expanded = !expanded }
            if (expanded) {
                if (worker.readings.isEmpty()) Text(nativeString(R.string.no_readings_were_recorded_during_this_worker))
                else worker.readings.forEach { Text(it, modifier = Modifier.padding(bottom = 6.dp)) }
            }
        }
        item {
            SectionHeading(nativeString(R.string.steps_and_phases))
            Text(nativeString(R.string.bars_show_when_work_happened_intervals_overlap))
            if (worker.intervals > spans.size) {
                Text(nativeString(R.string.timeline_intervals_shown, spans.size, worker.intervals))
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = longest, onClick = {
                    if (!longest) {
                        longest = true
                        scope.launch { list.scrollToItem(0) }
                    }
                }, label = { Text(nativeString(R.string.slowest_steps)) })
                FilterChip(selected = !longest, onClick = {
                    if (longest) {
                        longest = false
                        scope.launch { list.scrollToItem(0) }
                    }
                }, label = { Text(nativeString(R.string.time_order)) })
            }
            if (spans.isEmpty()) Text(nativeString(R.string.no_finished_intervals_were_recorded))
        }
        itemsIndexed(spans) { number, span ->
            val expanded = selected == number
            val color = if (span.group == "node") MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.tertiary
            val track = MaterialTheme.colorScheme.surfaceVariant
            Column(Modifier.padding(bottom = 4.dp)) {
                DisclosureRow(span.title + " · " + elapsed(span.duration), expanded) {
                    selected = if (expanded) null else number
                }
                // Time axes retain increasing left-to-right coordinates in RTL.
                Canvas(Modifier.fillMaxWidth().height(8.dp)) {
                    val pixels = size.width.toDouble() / worker.observed.coerceAtLeast(1)
                    val left = (span.offset * pixels).toFloat()
                    drawRect(track)
                    drawRect(color, Offset(left, 0f), Size((span.duration * pixels).toFloat().coerceAtLeast(1f), size.height))
                }
                Text(nativeString(R.string.timeline_start_end, elapsed(span.offset), elapsed(span.offset + span.duration)),
                    style = MaterialTheme.typography.bodySmall)
                if (expanded) {
                    span.attempt?.let { Text(nativeString(R.string.attempt_value, it)) }
                    span.tokens?.let { Text(nativeString(R.string.output_tokens_value, it)) }
                    Text(nativeString(R.string.timeline_start_boot, worker.start + span.offset))
                    Text(nativeString(R.string.timeline_duration, span.duration))
                    Text(nativeString(R.string.timeline_track, span.group))
                }
            }
        }
    }
}
