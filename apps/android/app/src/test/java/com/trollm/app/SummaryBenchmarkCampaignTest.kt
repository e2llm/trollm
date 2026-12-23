package com.trollm.app

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SummaryBenchmarkCampaignTest {
    private val profile = SummaryBenchmarkProfile.parse(resource("profile.json"))
    private val build = SummaryBenchmarkBuild("2.5.0", 94, "a".repeat(40))
    private val device = SummaryBenchmarkDevice(36, "arm64-v8a", 8192)
    private val ready = BenchmarkMeasurements(batteryBefore = 97, thermalBefore = 0)

    private fun resource(name: String): String = checkNotNull(javaClass.getResourceAsStream("/$name"))
        .bufferedReader().use { it.readText() }

    @Test
    fun selectFromTheLoadedHistoryWithoutLosingAnExplicitChoice() {
        val recent = SummaryBenchmarkCampaign.create(build, device, 60_000)
        val older = SummaryBenchmarkCampaign.create(build, device, 300_000)
        val empty = SummaryBenchmarkHistory(emptyList(), emptyList())
        val history = SummaryBenchmarkHistory(listOf(recent, older), listOf("unreadable"))
        assertNull(empty.selection(null, creatingNew = false))
        assertEquals(recent.id, history.selection(null, creatingNew = false))
        assertEquals(older.id, history.selection(older.id, creatingNew = false))
        assertEquals(recent.id, history.selection("unreadable", creatingNew = false))
        assertNull(history.selection(null, creatingNew = true))
        val deleted = history.copy(campaigns = listOf(older))
        assertEquals(older.id, deleted.selection(recent.id, creatingNew = false))
    }

    @Test
    fun failedStorageChecksClearStalePathsAndRecoverWithoutAFalseDownloadError() {
        val space = BenchmarkModelSpace(0, 0, 1024, BENCHMARK_RESULTS_SPACE)
        val verified = mapOf("model" to ModelDownloadCoordinator.State(path = "/verified"))
        val pending = SummaryBenchmarkPreparationState()
        assertFalse(pending.checked)
        assertFalse(pending.inspectionFailed)
        val ready = pending.afterInspection(verified, space)
        assertEquals("/verified", ready.paths["model"])
        val failed = ready.copy(verifying = "model").afterInspection(verified, null)
        assertTrue(failed.checked && failed.inspectionFailed)
        assertNull(failed.verifying)
        assertTrue(failed.models.isEmpty() && failed.paths.isEmpty())
        assertFalse(failed.transferFailed)
        assertEquals(ready, failed.afterInspection(verified, space))
        assertTrue(ready.copy(transferFailed = true).afterInspection(emptyMap(), space).transferFailed)
    }

    @Test
    fun historyIncludesUninitializedAndCorruptCampaignsInTheQuota() {
        val good = SummaryBenchmarkCampaign.create(build, device, 60_000)
        val ids = listOf(good.id) + List(BENCHMARK_MAX_CAMPAIGNS - 1) { java.util.UUID.randomUUID().toString() }
        val result = readBenchmarkHistory(ids) { id ->
            when (id) {
                good.id -> good
                ids[1] -> throw java.io.FileNotFoundException("No first journal")
                else -> SummaryBenchmarkCampaign.parse("truncated", profile)
            }
        }
        assertEquals(listOf(good), result.campaigns)
        assertEquals(ids.drop(1), result.unreadable)
        assertTrue(result.full)
        val afterDeletingOne = readBenchmarkHistory(ids.dropLast(1)) { good }
        assertEquals(ids.drop(1).dropLast(1), afterDeletingOne.unreadable)
        assertFalse(afterDeletingOne.full)
    }

    @Test
    fun cancelledHistoryReadNeverOffersToDeleteTheCampaign() {
        val cancelled = runCatching {
            readBenchmarkHistory(listOf(java.util.UUID.randomUUID().toString())) {
                throw kotlinx.coroutines.CancellationException()
            }
        }.exceptionOrNull()
        assertTrue(cancelled is kotlinx.coroutines.CancellationException)
    }

    @Test
    fun pinnedSixConfigurationsAndAll180OrderedCells() {
        assertEquals(7_353_512_288, profile.models.values.sumOf { it.sizeBytes })
        assertEquals(listOf("granite33-2b-iq3_m", "qwen35-2b-q4_0", "qwen35-2b-q4_k_m",
            "bitnet-i2s", "qwen35-2b-q3_k_m", "gemma2-2b-iq3_m"), profile.schedule.take(6).map { it.configId })
        assertEquals((1..180).toList(), profile.schedule.map { it.number })
        assertEquals(180, profile.schedule.map { it.taskId to it.configId }.toSet().size)
        assertEquals("T30", profile.schedule.last().taskId)
        assertEquals("bitnet-i2s", profile.schedule.last().configId)
        assertTrue(profile.schedule.zipWithNext().all { (a, b) -> a.configId != b.configId })
    }

    @Test
    fun lostPendingAttemptIsInterruptedAndRetryKeepsSameOrdinal() {
        val initial = SummaryBenchmarkCampaign.create(build, device, 60_000)
        val pending = initial.begin(profile.schedule.first(), ready)
        assertTrue(runCatching { pending.exportBytes() }.isFailure)
        val recovered = SummaryBenchmarkCampaign.parse(pending.storageJson().toString(), profile).recoverInterrupted()
        assertEquals(BenchmarkPause.RECOVERED, recovered.pause)
        assertNull(recovered.pending)
        assertEquals(1, recovered.nextNumber)
        assertEquals(BenchmarkOutcome.INTERRUPTED, recovered.attempts.single().outcome)
        assertEquals(97, recovered.attempts.single().measurements.batteryBefore)
        assertNull(recovered.attempts.single().measurements.elapsedMs)
        val retry = recovered.begin(profile.schedule.first(), ready)
        assertEquals(2, retry.pending?.attemptNumber)
        val completed = retry.finish(BenchmarkOutcome.COMPLETED, "stop", ready.copy(elapsedMs = 1_000))
        assertEquals(2, completed.nextNumber)
        assertEquals(1, completed.finishedCells)
        assertEquals(2, completed.attempts.size)
        assertTrue(runCatching { completed.begin(profile.schedule.first(), ready) }.isFailure)
        assertEquals(1, completed.begin(profile.schedule[1], ready).pending?.attemptNumber)
    }

    @Test
    fun retriesBlockedCellsAndRecordsFailuresWithoutRepeatingFinishedCells() {
        var campaign = SummaryBenchmarkCampaign.create(build, device, 300_000)
        campaign = campaign.begin(profile.schedule.first(), ready)
            .finish(BenchmarkOutcome.BLOCKED, null, ready, BenchmarkPause.MODEL_BLOCKED)
        assertEquals(1, campaign.nextNumber)
        assertFalse(campaign.complete)
        for (cell in profile.schedule) {
            val outcome = when (cell.number % 3) {
                0 -> BenchmarkOutcome.COMPLETED
                1 -> BenchmarkOutcome.TIMEOUT
                else -> BenchmarkOutcome.FAILED
            }
            campaign = campaign.begin(cell, ready).finish(outcome,
                "length".takeIf { outcome == BenchmarkOutcome.COMPLETED }, ready.copy(elapsedMs = 300_000))
            // Every cell survives reload in the exact committed position.
            campaign = SummaryBenchmarkCampaign.parse(campaign.storageJson().toString(), profile)
        }
        assertTrue(campaign.complete)
        assertEquals(181, campaign.attempts.size)
        assertEquals(180, campaign.finishedCells)
        assertEquals(60, campaign.attempts.count { it.outcome == BenchmarkOutcome.COMPLETED })
        assertEquals(60, campaign.attempts.count { it.outcome == BenchmarkOutcome.TIMEOUT })
        assertEquals(60, campaign.attempts.count { it.outcome == BenchmarkOutcome.FAILED })
        assertTrue(runCatching { campaign.begin(profile.schedule.last(), ready) }.isFailure)
        assertFalse(campaign.exportBytes().isEmpty())
    }

    @Test
    fun exactMeasureOnlyExportMatchesSharedFixture() {
        val expected = JSONObject(resource("summary-measurements.v1.json"))
        val internal = JSONObject(expected.toString()).put("format", "trollm.summary-benchmark-journal.v1")
            .put("pause", BenchmarkPause.MODEL_BLOCKED.name)
            .put("privateReply", "PRIVATE_REPLY_MARKER").put("rawPrompt", "PRIVATE_PROMPT_MARKER")
        val campaign = SummaryBenchmarkCampaign.parse(internal.toString(), profile)
        val export = campaign.exportBytes().toString(Charsets.UTF_8)
        assertFalse(export.contains("PRIVATE_REPLY_MARKER"))
        assertFalse(export.contains("PRIVATE_PROMPT_MARKER"))
        assertEquals(canonical(expected), canonical(JSONObject(export)))
        assertEquals(3, campaign.finishedCells)
        assertEquals(4, campaign.nextNumber)
    }

    private fun canonical(value: Any?): Any? = when (value) {
        JSONObject.NULL -> null
        is JSONObject -> value.keys().asSequence().associateWith { canonical(value.get(it)) }
        is JSONArray -> (0 until value.length()).map { canonical(value.get(it)) }
        is Number -> value.toLong()
        else -> value
    }

    @Test
    fun incompleteOrMismatchedJournalCannotSilentlySkipOrRepeatCells() {
        val initial = SummaryBenchmarkCampaign.create(build, device, 60_000)
        assertTrue(runCatching { initial.begin(profile.schedule[1], ready) }.isFailure)
        val pending = initial.begin(profile.schedule.first(), ready)
        assertTrue(runCatching { pending.begin(profile.schedule.first(), ready) }.isFailure)
        val bad = pending.storageJson().also { it.getJSONArray("attempts").getJSONObject(0).put("configId", "bitnet-i2s") }
        assertTrue(runCatching { SummaryBenchmarkCampaign.parse(bad.toString(), profile) }.isFailure)
        assertTrue(runCatching { SummaryBenchmarkCampaign.create(build, device, 120_000) }.isFailure)
        assertTrue(runCatching { initial.copy(id = "00112233-4455-6677-8899-aabbccddeeff") }.isFailure)
        assertTrue(runCatching { pending.finish(BenchmarkOutcome.FAILED, "stop", ready) }.isFailure)
    }
}
