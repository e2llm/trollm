package com.trollm.app

import java.util.UUID
import org.json.JSONArray
import org.json.JSONObject

internal const val BENCHMARK_PROTOCOL = "summary-30-v1"
internal const val BENCHMARK_PROFILE = "android-phone-v1"
internal const val BENCHMARK_FORMAT = "trollm.summary-measurements.v1"
internal const val BENCHMARK_WORKLOAD_SIZE = 180
internal const val BENCHMARK_MAX_ATTEMPTS = 1_800
internal const val BENCHMARK_MAX_EXPORT_BYTES = 2 * 1024 * 1024
internal val BENCHMARK_DEADLINES_MS = setOf(60_000L, 300_000L)

internal data class SummaryBenchmarkCell(val number: Int, val configId: String, val taskId: String)

internal data class SummaryBenchmarkProfile(
    val models: Map<String, ModelRequirement>,
    val schedule: List<SummaryBenchmarkCell>,
) {
    init {
        require(models.size == 6 && models.values.sumOf { it.sizeBytes } == 7_353_512_288L)
        require(schedule.size == BENCHMARK_WORKLOAD_SIZE)
        require(schedule.map { it.number } == (1..BENCHMARK_WORKLOAD_SIZE).toList())
        require(schedule.map { it.configId to it.taskId }.toSet().size == BENCHMARK_WORKLOAD_SIZE)
        require(schedule.all { it.configId in models && it.taskId.matches(Regex("T(?:0[1-9]|[12][0-9]|30)")) })
        require(schedule.take(6).map { it.configId }.toSet() == models.keys)
    }

    val setup: FlowSetup get() = FlowSetup(
        BENCHMARK_PROTOCOL, null, null, null, models, emptyMap(),
    )

    companion object {
        fun parse(raw: String): SummaryBenchmarkProfile {
            val json = JSONObject(raw)
            require(json.getString("protocolId") == BENCHMARK_PROTOCOL && json.getString("profileId") == BENCHMARK_PROFILE)
            val settings = json.getJSONObject("settings")
            val models = json.getJSONArray("models").let { array ->
                (0 until array.length()).associate { index ->
                    val row = array.getJSONObject(index)
                    row.getString("configId") to ModelRequirement(
                        label = row.getString("label"), url = row.getString("url"),
                        sha256 = row.getString("sha256"), sizeBytes = row.getLong("sizeBytes"),
                        ctx = settings.getInt("contextTokens"), temperature = settings.getDouble("temperature"),
                        topP = settings.getDouble("topP"), engine = ModelEngine.parse(row.getString("engine")),
                    ).also { it.validate() }
                }
            }
            val schedule = json.getJSONArray("schedule").let { array ->
                (0 until array.length()).map { index ->
                    val row = array.getJSONObject(index)
                    SummaryBenchmarkCell(row.getInt("number"), row.getString("configId"), row.getString("taskId"))
                }
            }
            return SummaryBenchmarkProfile(models, schedule)
        }
    }
}

internal data class SummaryBenchmarkBuild(val appVersion: String, val versionCode: Int, val sourceRevision: String) {
    init {
        require(Regex("[0-9]{1,9}\\.[0-9]{1,9}\\.[0-9]{1,9}").matches(appVersion))
        require(versionCode in 1..2_100_000_000 && Regex("[0-9a-f]{40}").matches(sourceRevision))
    }
}

internal data class SummaryBenchmarkDevice(val androidApi: Int, val abi: String, val ramMiB: Long?) {
    init {
        require(androidApi in 33..999 && abi in setOf("arm64-v8a", "x86_64"))
        require(ramMiB == null || (ramMiB in 1024L..1_048_576L && ramMiB % 1024L == 0L))
    }

    fun json() = JSONObject().put("androidApi", androidApi).put("abi", abi).put("ramMiB", ramMiB ?: JSONObject.NULL)
}

internal enum class BenchmarkOutcome(val wire: String, val terminal: Boolean) {
    RUNNING("running", false),
    COMPLETED("completed", true),
    TIMEOUT("timeout", true),
    FAILED("failed", true),
    BLOCKED("blocked", false),
    INTERRUPTED("interrupted", false);

    companion object {
        fun parse(value: String) = entries.single { it.wire == value }
    }
}

internal enum class BenchmarkPause {
    USER, UNAVAILABLE, POWER, RESERVE, HEAT, MEMORY, SERVICE_TIMEOUT, RECOVERED,
    MODEL_BLOCKED, ATTEMPT_LIMIT, STORAGE, WORKER_BUSY, START_ERROR,
}

internal data class BenchmarkMeasurements(
    val elapsedMs: Long? = null,
    val weightVerifyMs: Long? = null,
    val loadMs: Long? = null,
    val prepareMs: Long? = null,
    val prefillMs: Long? = null,
    val generationMs: Long? = null,
    val firstSampledTokenMs: Long? = null,
    val inputTokens: Long? = null,
    val outputTokens: Long? = null,
    val batteryBefore: Int? = null,
    val batteryAfter: Int? = null,
    val thermalBefore: Int? = null,
    val thermalAfter: Int? = null,
    val peakPssKiB: Long? = null,
) {
    init {
        require(listOf(elapsedMs, weightVerifyMs, loadMs, prepareMs, prefillMs, generationMs,
            firstSampledTokenMs, peakPssKiB).all { it == null || it in 0L..9_007_199_254_740_991L })
        require(listOf(inputTokens, outputTokens).all { it == null || it in 0L..4096L })
        require(listOf(batteryBefore, batteryAfter).all { it == null || it in 0..100 })
        require(listOf(thermalBefore, thermalAfter).all { it == null || it in 0..6 })
    }

    fun writeTo(target: JSONObject) {
        target.put("elapsedMs", elapsedMs ?: JSONObject.NULL)
            .put("weightVerifyMs", weightVerifyMs ?: JSONObject.NULL)
            .put("loadMs", loadMs ?: JSONObject.NULL)
            .put("prepareMs", prepareMs ?: JSONObject.NULL)
            .put("prefillMs", prefillMs ?: JSONObject.NULL)
            .put("generationMs", generationMs ?: JSONObject.NULL)
            .put("firstSampledTokenMs", firstSampledTokenMs ?: JSONObject.NULL)
            .put("inputTokens", inputTokens ?: JSONObject.NULL)
            .put("outputTokens", outputTokens ?: JSONObject.NULL)
            .put("batteryBefore", batteryBefore ?: JSONObject.NULL)
            .put("batteryAfter", batteryAfter ?: JSONObject.NULL)
            .put("thermalBefore", thermalBefore ?: JSONObject.NULL)
            .put("thermalAfter", thermalAfter ?: JSONObject.NULL)
            .put("peakPssKiB", peakPssKiB ?: JSONObject.NULL)
    }

    companion object {
        fun parse(row: JSONObject) = BenchmarkMeasurements(
            row.nullableLong("elapsedMs"), row.nullableLong("weightVerifyMs"), row.nullableLong("loadMs"),
            row.nullableLong("prepareMs"), row.nullableLong("prefillMs"), row.nullableLong("generationMs"),
            row.nullableLong("firstSampledTokenMs"), row.nullableLong("inputTokens"), row.nullableLong("outputTokens"),
            row.nullableInt("batteryBefore"), row.nullableInt("batteryAfter"), row.nullableInt("thermalBefore"),
            row.nullableInt("thermalAfter"), row.nullableLong("peakPssKiB"),
        )
    }
}

internal data class BenchmarkAttempt(
    val cell: SummaryBenchmarkCell,
    val attemptNumber: Int,
    val outcome: BenchmarkOutcome,
    val finish: String? = null,
    val measurements: BenchmarkMeasurements = BenchmarkMeasurements(),
) {
    init {
        require(attemptNumber in 1..BENCHMARK_MAX_ATTEMPTS)
        require(if (outcome == BenchmarkOutcome.COMPLETED) finish in setOf("stop", "length") else finish == null)
    }

    fun json(): JSONObject = JSONObject()
        .put("number", cell.number).put("configId", cell.configId).put("taskId", cell.taskId)
        .put("attemptNumber", attemptNumber).put("outcome", outcome.wire).put("finish", finish ?: JSONObject.NULL)
        .also(measurements::writeTo)

    companion object {
        fun parse(row: JSONObject) = BenchmarkAttempt(
            SummaryBenchmarkCell(row.getInt("number"), row.getString("configId"), row.getString("taskId")),
            row.getInt("attemptNumber"), BenchmarkOutcome.parse(row.getString("outcome")),
            row.get("finish").takeUnless { it == JSONObject.NULL } as String?, BenchmarkMeasurements.parse(row),
        )
    }
}

/** Every transition is immutable. The store publishes each transition atomically
 * before entering native inference or advancing to a different scheduled cell. */
internal data class SummaryBenchmarkCampaign(
    val id: String,
    val build: SummaryBenchmarkBuild,
    val device: SummaryBenchmarkDevice,
    val deadlineMs: Long,
    val attempts: List<BenchmarkAttempt> = emptyList(),
    val pause: BenchmarkPause? = null,
) {
    init {
        require(validCampaignId(id) && deadlineMs in BENCHMARK_DEADLINES_MS)
        require(attempts.size <= BENCHMARK_MAX_ATTEMPTS)
    }

    val finishedCells: Int get() = attempts.count { it.outcome.terminal }
    val complete: Boolean get() = finishedCells == BENCHMARK_WORKLOAD_SIZE
    val pending: BenchmarkAttempt? get() = attempts.lastOrNull()?.takeIf { it.outcome == BenchmarkOutcome.RUNNING }
    val nextNumber: Int get() = finishedCells + 1
    val attemptLimitReached: Boolean get() = attempts.size >= BENCHMARK_MAX_ATTEMPTS

    fun validate(profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
        var next = 1
        var retry = 1
        attempts.forEachIndexed { index, row ->
            require(next <= BENCHMARK_WORKLOAD_SIZE && row.cell == profile.schedule[next - 1] && row.attemptNumber == retry)
            require(row.outcome != BenchmarkOutcome.RUNNING || index == attempts.lastIndex)
            if (row.outcome.terminal) {
                next++
                retry = 1
            } else {
                retry++
            }
        }
        return this
    }

    fun begin(cell: SummaryBenchmarkCell, before: BenchmarkMeasurements): SummaryBenchmarkCampaign {
        require(!complete && !attemptLimitReached && pending == null && cell.number == nextNumber)
        val previous = attempts.lastOrNull()?.takeIf { it.cell == cell }
        return copy(attempts = attempts + BenchmarkAttempt(cell, (previous?.attemptNumber ?: 0) + 1,
            BenchmarkOutcome.RUNNING, measurements = before), pause = null)
    }

    fun finish(outcome: BenchmarkOutcome, finish: String?, measurements: BenchmarkMeasurements, pause: BenchmarkPause? = null): SummaryBenchmarkCampaign {
        val row = checkNotNull(pending)
        require(outcome != BenchmarkOutcome.RUNNING)
        require(measurements.batteryBefore == row.measurements.batteryBefore && measurements.thermalBefore == row.measurements.thermalBefore)
        return copy(attempts = attempts.dropLast(1) + row.copy(outcome = outcome, finish = finish, measurements = measurements), pause = pause)
    }

    fun recoverInterrupted(): SummaryBenchmarkCampaign = pending?.let {
        finish(BenchmarkOutcome.INTERRUPTED, null, it.measurements, BenchmarkPause.RECOVERED)
    } ?: this

    private fun header(): JSONObject = JSONObject()
        .put("campaignId", id).put("protocolId", BENCHMARK_PROTOCOL).put("profileId", BENCHMARK_PROFILE)
        .put("appVersion", build.appVersion).put("versionCode", build.versionCode).put("sourceRevision", build.sourceRevision)
        .put("deadlineMs", deadlineMs).put("device", device.json())
        .put("attempts", JSONArray(attempts.map { it.json() }))

    fun storageJson(): JSONObject = header().put("format", "trollm.summary-benchmark-journal.v1")
        .put("pause", pause?.name ?: JSONObject.NULL)

    /** This projection cannot include local replies, prompts, traces, paths or
     * hardware identifiers. Only the versioned measurement contract is emitted. */
    fun exportBytes(): ByteArray {
        require(pending == null)
        return header().put("format", BENCHMARK_FORMAT).toString().toByteArray(Charsets.UTF_8).also {
            require(it.size <= BENCHMARK_MAX_EXPORT_BYTES)
        }
    }

    companion object {
        fun create(build: SummaryBenchmarkBuild, device: SummaryBenchmarkDevice, deadlineMs: Long) =
            SummaryBenchmarkCampaign(UUID.randomUUID().toString(), build, device, deadlineMs)

        fun parse(raw: String, profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
            val json = JSONObject(raw)
            require(json.getString("format") == "trollm.summary-benchmark-journal.v1")
            require(json.getString("protocolId") == BENCHMARK_PROTOCOL && json.getString("profileId") == BENCHMARK_PROFILE)
            val device = json.getJSONObject("device")
            val attempts = json.getJSONArray("attempts")
            require(attempts.length() <= BENCHMARK_MAX_ATTEMPTS)
            return SummaryBenchmarkCampaign(json.getString("campaignId"),
                SummaryBenchmarkBuild(json.getString("appVersion"), json.getInt("versionCode"), json.getString("sourceRevision")),
                SummaryBenchmarkDevice(device.getInt("androidApi"), device.getString("abi"), device.nullableLong("ramMiB")),
                json.getLong("deadlineMs"), (0 until attempts.length()).map { BenchmarkAttempt.parse(attempts.getJSONObject(it)) },
                json.get("pause").takeUnless { it == JSONObject.NULL }?.let { BenchmarkPause.valueOf(it as String) },
            ).validate(profile)
        }
    }
}

internal fun validCampaignId(id: String): Boolean = Regex("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}").matches(id)

private fun JSONObject.nullableLong(key: String): Long? = when (val value = get(key)) {
    JSONObject.NULL -> null
    is Int -> value.toLong()
    is Long -> value
    else -> error("Invalid numeric measurement")
}

private fun JSONObject.nullableInt(key: String): Int? = nullableLong(key)?.let(Math::toIntExact)
