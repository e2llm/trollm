package com.trollm.app.ui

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
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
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

internal fun elapsed(ns: Long, locale: Locale = Locale.getDefault()): String {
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

internal fun readTimelines(text: String, locale: Locale = Locale.getDefault()): List<WorkerTimeline> =
    JSONArray(text).rows().map { worker ->
        val spans = worker.getJSONArray("spans").rows().map { item ->
            TimelineSlice(
                item.getString("title"), item.getString("group"), item.getLong("offsetNs"),
                item.getLong("durationNs"), item.optionalLong("attempt"), item.optionalLong("tokensOut"),
            )
        }
        val footer = worker.getBoolean("footer")
        val warnings = buildList {
            if (!footer) add("Interrupted capture. The end time and final loss counts are unknown.")
            if (worker.getBoolean("separateClock")) add("Different or unknown boot clock. The gap to the previous worker is unknown.")
            if (worker.getBoolean("legacy")) add("Older recording. Some model phases may be missing.")
            val events = worker.getLong("droppedEvents")
            val polls = worker.getLong("droppedPolls")
            val gaps = worker.getLong("longPollGaps")
            val incomplete = worker.getLong("incomplete")
            if (events > 0 || polls > 0) add("Known losses · $events events and $polls hardware polls")
            if (gaps > 0) add("Long gaps between hardware polls · $gaps")
            if (incomplete > 0) add("Intervals with a missing start or end · $incomplete")
            for (entry in worker.getJSONArray("unfinished").rows()) {
                add(entry.getString("title") + " started at +" + elapsed(entry.getLong("offsetNs"), locale) + " · end unknown")
            }
        }
        val readings = worker.getJSONObject("readings")
        val format = NumberFormat.getNumberInstance(locale).apply { maximumFractionDigits = 3 }
        val ranges = readings.keys().asSequence().sorted().map { key ->
            val item = readings.getJSONObject(key)
            val metric = key.replace('_', ' ').replaceFirstChar { it.uppercase() }
            val (scale, unit) = when (val u = item.getString("unit")) {
                "0.1 degC" -> 0.1 to "°C"
                "KiB" -> 1.0 / 1024 to "MiB"
                "bytes" -> 1.0 / 1048576 to "MiB"
                "uA" -> 0.001 to "mA"
                else -> 1.0 to u
            }
            val low = format.format(item.getDouble("minimum") * scale)
            val high = format.format(item.getDouble("maximum") * scale)
            val range = if (low == high) low else "$low to $high"
            val peak = elapsed(item.getLong("peakAtNs"), locale)
            "$metric · $range $unit · peak at +$peak · " + item.getLong("count") + " sampled"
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
    SecondaryAction("View timeline", enabled = enabled, onClick = { opened = true })
    if (!opened) return
    var result by remember(id) { mutableStateOf<List<WorkerTimeline>?>(null) }
    var failed by remember(id) { mutableStateOf(false) }
    LaunchedEffect(id) {
        val read = withContext(Dispatchers.IO) { catchingOperation { readTimelines(load()) } }
        result = read.getOrNull()
        failed = read.isFailure
    }
    Dialog(onDismissRequest = { opened = false }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.safeDrawingPadding().padding(horizontal = 16.dp)) {
                ScreenHeader(title = "Run timeline", onBack = { opened = false })
                when {
                    failed -> Text("Could not read the timeline. Close this view to try saving the original trace.")
                    result == null -> Text("Reading measurements on this device…")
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
    LaunchedEffect(index, longest) { list.scrollToItem(0) }
    if (workers.size > 1) Row(
        modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        workers.indices.forEach { n ->
            FilterChip(selected = index == n, onClick = { index = n }, label = { Text("Worker " + (n + 1)) })
        }
    }
    LazyColumn(Modifier.fillMaxWidth(), state = list, verticalArrangement = Arrangement.spacedBy(10.dp)) {
        item {
            ContentCard {
                SectionHeading(if (worker.footer) "Recorded time" else "Observed at least")
                Text(elapsed(worker.observed), style = MaterialTheme.typography.headlineMedium)
                worker.firstToken?.let { Text("First sampled token at +" + elapsed(it)) }
                Text("Clock segment " + worker.segment + " · Times start at worker capture.")
                if (index > 0 && worker.segment == workers[index - 1].segment) {
                    val previous = workers[index - 1]
                    val delta = worker.displayStart - previous.displayStart - previous.observed
                    if (previous.footer) Text(if (delta < 0) "Overlap with previous worker · " + elapsed(-delta)
                        else "Between workers · " + elapsed(delta))
                }
                worker.warnings.forEach { Text(it, color = MaterialTheme.colorScheme.error) }
            }
        }
        item {
            var expanded by rememberSaveable(index) { mutableStateOf(false) }
            DisclosureRow("Hardware readings", expanded) { expanded = !expanded }
            if (expanded) {
                if (worker.readings.isEmpty()) Text("No readings were recorded during this worker.")
                else worker.readings.forEach { Text(it, modifier = Modifier.padding(bottom = 6.dp)) }
            }
        }
        item {
            SectionHeading("Steps and phases")
            Text("Bars show when work happened. Intervals overlap, so adding them can overstate elapsed time.")
            if (worker.intervals > spans.size) {
                Text("Showing " + spans.size + " of " + worker.intervals +
                    " finished intervals. Save the Perfetto trace for all recorded events.")
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(selected = longest, onClick = { longest = true }, label = { Text("Slowest steps") })
                FilterChip(selected = !longest, onClick = { longest = false }, label = { Text("Time order") })
            }
            if (spans.isEmpty()) Text("No finished intervals were recorded.")
        }
        itemsIndexed(spans) { number, span ->
            val expanded = selected == number
            val color = if (span.group == "node") MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.tertiary
            val track = MaterialTheme.colorScheme.surfaceVariant
            Column(Modifier.padding(bottom = 4.dp)) {
                DisclosureRow(span.title + " · " + elapsed(span.duration), expanded) {
                    selected = if (expanded) null else number
                }
                Canvas(Modifier.fillMaxWidth().height(8.dp)) {
                    val pixels = size.width.toDouble() / worker.observed.coerceAtLeast(1)
                    val left = (span.offset * pixels).toFloat()
                    drawRect(track)
                    drawRect(color, Offset(left, 0f), Size((span.duration * pixels).toFloat().coerceAtLeast(1f), size.height))
                }
                Text("+" + elapsed(span.offset) + " to +" + elapsed(span.offset + span.duration),
                    style = MaterialTheme.typography.bodySmall)
                if (expanded) {
                    span.attempt?.let { Text("Attempt $it") }
                    span.tokens?.let { Text("Output tokens · $it") }
                    Text("Start since boot · " + (worker.start + span.offset) + " ns")
                    Text("Duration · " + span.duration + " ns")
                    Text("Track · " + span.group)
                }
            }
        }
    }
}
