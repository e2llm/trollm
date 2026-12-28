package com.trollm.app

import com.trollm.app.ui.measurementRows
import java.io.IOException
import java.nio.file.Files
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class SummaryBenchmarkReliabilityTest {
    private fun resource(name: String) = checkNotNull(javaClass.getResourceAsStream("/$name")).bufferedReader().use { it.readText() }
    private val profile = SummaryBenchmarkProfile.parse(resource("profile.json"))
    private val initial = SummaryBenchmarkCampaign.create(
        SummaryBenchmarkBuild("2.5.2", 95, "b".repeat(40)),
        SummaryBenchmarkDevice(36, "arm64-v8a", 8192, BenchmarkHardware.capture("Acme", "A", "B", null)),
        60_000,
    )
    private val pending = initial.begin(profile.schedule.first(), BenchmarkMeasurements())
    private val complete = pending.finish(BenchmarkOutcome.COMPLETED, "stop", BenchmarkMeasurements(elapsedMs = 14))

    @Test fun newHardwareIsCapturedOnceAndSurvivesEveryProjection() {
        val expected = JSONObject(resource("summary-measurements.v2.json"))
        val journal = JSONObject(expected.toString()).put("format", "trollm.summary-benchmark-journal.v2")
            .put("pause", "MODEL_BLOCKED").put("reply", "private reply")
        val campaign = SummaryBenchmarkCampaign.parse(journal.toString(), profile)
        assertEquals("試験機 ٢", campaign.device.hardware!!.model)
        assertNull(campaign.device.hardware.socModel)
        assertTrue(JsonValues.same(expected, JSONObject(campaign.exportBytes().toString(Charsets.UTF_8))))
        assertEquals(campaign, SummaryBenchmarkCampaign.parse(campaign.storageJson().toString(), profile))
        val whollyUnknown = BenchmarkHardware.capture(null, "", "unknown", "  ")
        assertEquals(4, JSONObject().also(whollyUnknown::writeTo).length())
        assertTrue(JsonValues.keys(JSONObject().also(whollyUnknown::writeTo)).all { key ->
            JSONObject().also(whollyUnknown::writeTo).isNull(key)
        })
    }

    @Test fun buildDeviceAndJournalCannotBeMixedOrDowngraded() {
        fun rejects(change: (JSONObject) -> Unit) {
            val json = complete.storageJson().also(change)
            assertTrue(runCatching { SummaryBenchmarkCampaign.parse(json.toString(), profile) }.isFailure)
        }
        rejects { it.put("format", "trollm.summary-benchmark-journal.v1") }
        rejects { it.put("versionCode", 94) }
        rejects { it.put("versionCode", 95.1) }
        rejects { it.getJSONObject("device").remove("socModel") }
        rejects { it.getJSONObject("device").put("socManufacturer", 12) }
        rejects { it.getJSONObject("device").put("model", " unknown ") }
        rejects { it.getJSONObject("device").put("serial", "serial") }
        rejects {
            it.put("format", "trollm.summary-benchmark-journal.v1")
            it.put("device", SummaryBenchmarkDevice(36, "arm64-v8a", 8192).json())
        }
        assertTrue(runCatching { complete.copy(device = complete.device.copy(hardware = null)) }.isFailure)
    }

    @Test fun hardwareNormalizationIsBoundedInUtf8AndRefusesMisleadingLabels() {
        assertEquals("É", BenchmarkHardware.label(" E\u0301 "))
        assertEquals("機".repeat(42), BenchmarkHardware.label("機".repeat(42)))
        assertEquals("x".repeat(128), BenchmarkHardware.label("x".repeat(128)))
        for (bad in listOf("機".repeat(43), "x".repeat(129), "UnKnOwN", "A\u202eB", "A\u200bB",
            "A\u0000B", "A\nB", "A\u2029B", "A\uD800B", "A\uFFFDB")) assertNull(BenchmarkHardware.label(bad))
        val text = "x".repeat(511) + "📱" + "אב".repeat(1000)
        val rows = measurementRows(text)
        assertTrue(rows.all { it.length <= 512 && !it.last().isHighSurrogate() })
        assertEquals(text, rows.joinToString(""))
    }

    @Test fun anUncertainDiskCommitCanBeRetriedWithoutRepeatingNativeWorkOrOverwritingANewerRecord() {
        val recovery = BenchmarkCommitRecovery()
        assertTrue(runCatching { recovery.save(pending, complete) { throw IOException() } }.isFailure)
        assertEquals(complete, recovery.result)
        assertEquals(1, recovery.result!!.finishedCells)
        assertTrue(recovery.result!!.exportBytes().contentEquals(complete.exportBytes()))
        var writes = 0
        assertTrue(runCatching { recovery.retry(initial) { writes++ } }.isFailure)
        assertEquals(0, writes)
        assertEquals(complete, recovery.result)
        recovery.retry(pending) { writes++; assertEquals(complete, it) }
        assertNull(recovery.result)
        assertEquals(1, writes)
        // An AtomicFile rename could have completed before read-back failed.
        runCatching { recovery.save(pending, complete) { throw IOException() } }
        recovery.retry(complete) { writes++ }
        assertEquals(1, writes)
        assertNull(recovery.result)
        assertTrue(runCatching { recovery.retry(complete) { writes++ } }.isFailure)
    }

    @Test fun retainedBytesIncludeAtomicFilesAndRepliesButNeverFollowLinks() {
        val root = Files.createTempDirectory("summary-retained")
        try {
            assertEquals(0L, retainedBenchmarkBytes(root.toFile()))
            val campaign = Files.createDirectory(root.resolve(initial.id))
            Files.write(campaign.resolve("campaign.json"), byteArrayOf(1, 2))
            Files.write(campaign.resolve("campaign.json.new"), byteArrayOf(1))
            val replies = Files.createDirectory(campaign.resolve("replies"))
            Files.write(replies.resolve("1-1.txt"), "試".toByteArray())
            assertEquals(6L, retainedBenchmarkBytes(root.toFile()))
            Files.createSymbolicLink(replies.resolve("2-1.txt"), campaign.resolve("campaign.json"))
            assertNull(retainedBenchmarkBytes(root.toFile()))
        } finally {
            root.toFile().deleteRecursively()
        }
    }

    @Test fun workerExceptionPowerAndLatePauseHaveDistinctOutcomes() {
        val interrupted = BenchmarkOutcome.INTERRUPTED
        val completed = BenchmarkOutcome.COMPLETED
        assertEquals(BenchmarkDecision(completed, BenchmarkPause.USER),
            benchmarkDecision(true, completed, BenchmarkPause.USER, null))
        assertEquals(BenchmarkDecision(BenchmarkOutcome.TIMEOUT, BenchmarkPause.SERVICE_TIMEOUT),
            benchmarkDecision(true, BenchmarkOutcome.TIMEOUT, BenchmarkPause.SERVICE_TIMEOUT, null))
        assertEquals(BenchmarkDecision(interrupted, BenchmarkPause.WORKER_ERROR),
            benchmarkDecision(true, null, null, null))
        assertEquals(BenchmarkDecision(BenchmarkOutcome.BLOCKED, BenchmarkPause.MODEL_BLOCKED),
            benchmarkDecision(false, null, null, null))
        assertEquals(BenchmarkDecision(BenchmarkOutcome.FAILED, null),
            benchmarkDecision(true, BenchmarkOutcome.FAILED, null, null))
        for (safety in benchmarkSafetyPauses) {
            assertEquals(BenchmarkDecision(interrupted, safety), benchmarkDecision(true, completed, BenchmarkPause.USER, safety))
        }
    }

    @Test fun idleHistorySkipsRepeatedChecksButPendingCommandsAndStallsRetainControl() {
        assertFalse(needsOwnershipPoll(false, false, false))
        assertTrue(needsOwnershipPoll(true, false, false))
        assertTrue(needsOwnershipPoll(null, false, false))
        assertTrue(needsOwnershipPoll(false, true, false))
        assertTrue(needsOwnershipPoll(false, false, true))
        assertFalse(benchmarkCanDeleteFile(null, null))
        assertFalse(benchmarkCanDeleteFile("same-name-first-inode", "same-name-second-inode"))
        assertTrue(benchmarkCanDeleteFile("verified", "verified"))
    }

    @Test fun unavailableHardwareInOldAndNewJournalsDoesNotImplyADeviceMismatch() {
        val legacy = complete.copy(build = SummaryBenchmarkBuild("2.5.0", 94, "a".repeat(40)),
            device = complete.device.copy(hardware = null))
        val unknown = complete.copy(device = complete.device.copy(hardware = BenchmarkHardware.capture(null, null, null, null)))
        assertEquals(BenchComparison(1, 14L, 14L), compareBenchmarks(legacy, unknown))
        assertEquals(BenchComparison(1, 14L, 14L), compareBenchmarks(unknown, legacy))
    }

    @Test fun comparisonCountsOnlyPairedCompletionsWithElapsedTimes() {
        val other = initial.copy(id = java.util.UUID.randomUUID().toString())
        assertEquals(BenchComparison(0, 0L, 0L), compareBenchmarks(complete, other))
        val timeout = other.begin(profile.schedule.first(), BenchmarkMeasurements())
            .finish(BenchmarkOutcome.TIMEOUT, null, BenchmarkMeasurements(elapsedMs = 60_001))
        assertEquals(BenchComparison(0, 0L, 0L), compareBenchmarks(complete, timeout))
        val done = other.begin(profile.schedule.first(), BenchmarkMeasurements())
            .finish(BenchmarkOutcome.COMPLETED, "length", BenchmarkMeasurements(elapsedMs = 19))
        assertEquals(BenchComparison(1, 14L, 19L), compareBenchmarks(complete, done))
    }
}
