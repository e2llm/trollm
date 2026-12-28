package com.trollm.app

import android.app.ActivityManager
import android.content.Context
import android.os.Build
import android.os.Process
import android.util.AtomicFile
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.attribute.BasicFileAttributes
import kotlinx.coroutines.CancellationException

internal const val BENCHMARK_RESULTS_SPACE = 96L * 1024 * 1024
internal const val BENCHMARK_MAX_CAMPAIGNS = 20
private const val JOURNAL_LIMIT = BENCHMARK_MAX_EXPORT_BYTES + 4096
private const val REPLY_LIMIT = 24 * 1024

internal fun currentBenchmarkBuild() = SummaryBenchmarkBuild(BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE, BuildConfig.SOURCE_REVISION)

internal fun currentBenchmarkDevice(context: Context): SummaryBenchmarkDevice {
    require(Process.is64Bit())
    val abi = when (System.getProperty("os.arch")) {
        "aarch64", "arm64" -> "arm64-v8a"
        "x86_64", "amd64" -> "x86_64"
        else -> error("Unsupported process ABI")
    }
    val roundedRam = runCatching {
        val manager = requireNotNull(context.getSystemService(ActivityManager::class.java))
        val memory = ActivityManager.MemoryInfo().also(manager::getMemoryInfo)
        (memory.totalMem / (1024L * 1024 * 1024)) * 1024L
    }.getOrNull()?.takeIf { it > 0 }
    return SummaryBenchmarkDevice(Build.VERSION.SDK_INT, abi, roundedRam,
        BenchmarkHardware.capture(Build.MANUFACTURER, Build.MODEL, Build.SOC_MANUFACTURER, Build.SOC_MODEL))
}

/** A process can die between reserving the directory and committing the
 * first journal. Keep every ID visible and counted, even if its current
 * contents are unreadable. A read error is never authority to erase it. */
internal data class SummaryBenchmarkHistory(
    val campaigns: List<SummaryBenchmarkCampaign>,
    val unreadable: List<String>,
    val unsaved: Set<String> = emptySet(),
    val retainedBytes: Long? = null,
    val inventoryFailed: Boolean = false,
) {
    val count: Int get() = campaigns.size + unreadable.size
    val full: Boolean get() = count >= BENCHMARK_MAX_CAMPAIGNS

    /** Called on the just-loaded snapshot. The first entry is the most recent. */
    fun selection(previous: String?, creatingNew: Boolean): String? = when {
        creatingNew -> null
        campaigns.any { it.id == previous } -> previous
        else -> campaigns.firstOrNull()?.id
    }
}

internal fun readBenchmarkHistory(
    ids: List<String>,
    load: (String) -> SummaryBenchmarkCampaign,
): SummaryBenchmarkHistory {
    val campaigns = mutableListOf<SummaryBenchmarkCampaign>()
    val unreadable = mutableListOf<String>()
    for (id in ids) {
        try {
            val campaign = load(id)
            require(campaign.id == id)
            campaigns.add(campaign)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            unreadable.add(id)
        }
    }
    return SummaryBenchmarkHistory(campaigns, unreadable)
}

/** Measure only bounded, regular files under the journal root. Include
 * replies and AtomicFile staging/backup files. An unreadable directory
 * or unexpected link is not the same thing as a zero-byte history. */
internal fun retainedBenchmarkBytes(root: File): Long? = try {
    fun measure(file: File, depth: Int): Long {
        val attributes = Files.readAttributes(file.toPath(), BasicFileAttributes::class.java, LinkOption.NOFOLLOW_LINKS)
        if (attributes.isRegularFile) return attributes.size()
        require(attributes.isDirectory && depth <= 2)
        val children = checkNotNull(file.listFiles())
        require(children.size <= BENCHMARK_MAX_ATTEMPTS * 3 + 32)
        return children.fold(0L) { total, child -> Math.addExact(total, measure(child, depth + 1)) }
    }
    if (Files.notExists(root.toPath(), LinkOption.NOFOLLOW_LINKS)) 0L else measure(root, 0)
} catch (_: Exception) {
    null
}

/** At most one measured call can await a failed atomic commit. Preserve
 * that exact transition in memory while the user frees space. Retrying
 * never overwrites an unrelated journal and never invokes the model again. */
internal class BenchmarkCommitRecovery {
    private var previous: SummaryBenchmarkCampaign? = null
    var result: SummaryBenchmarkCampaign? = null
        private set

    fun save(before: SummaryBenchmarkCampaign, after: SummaryBenchmarkCampaign,
        write: (SummaryBenchmarkCampaign) -> Unit) {
        check(result == null && before.id == after.id && after.pending == null)
        try {
            write(after)
        } catch (error: Exception) {
            previous = before
            result = after
            throw error
        }
    }

    fun retry(current: SummaryBenchmarkCampaign, write: (SummaryBenchmarkCampaign) -> Unit) {
        val saved = checkNotNull(result)
        check(current == previous || current == saved)
        if (current != saved) write(saved)
        forget(saved.id)
    }

    fun forget(id: String) {
        if (result?.id == id) {
            previous = null
            result = null
        }
    }
}

/** No shared model files are owned by this journal. Deleting a campaign only
 * removes that campaign's local measurements and optional replies. */
internal class SummaryBenchmarkStorage private constructor(context: Context) {
    private val root = File(context.applicationContext.filesDir, "trollm/summary-benchmark")

    private val recovery = BenchmarkCommitRecovery()

    @Synchronized
    fun ids(): List<String> {
        if (Files.notExists(root.toPath(), LinkOption.NOFOLLOW_LINKS)) return emptyList()
        if (!Files.isDirectory(root.toPath(), LinkOption.NOFOLLOW_LINKS)) throw IOException()
        val children = root.listFiles() ?: throw IOException()
        return children.filter { validCampaignId(it.name) }
            .sortedByDescending { File(it, "campaign.json").lastModified() }.map { it.name }
    }

    @Synchronized
    fun history(profile: SummaryBenchmarkProfile): SummaryBenchmarkHistory {
        val ids = try { ids() } catch (_: Exception) {
            return SummaryBenchmarkHistory(listOfNotNull(recovery.result), emptyList(),
                unsaved = setOfNotNull(recovery.result?.id), inventoryFailed = true)
        }
        val loaded = readBenchmarkHistory((listOfNotNull(recovery.result?.id) + ids).distinct()) { id ->
            snapshot(id, profile)
        }
        return loaded.copy(unsaved = setOfNotNull(recovery.result?.id), retainedBytes = retainedBenchmarkBytes(root))
    }

    @Synchronized
    fun snapshot(id: String, profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
        recovery.result?.takeIf { it.id == id }?.let { return it }
        val original = read(id, profile)
        if (original.pending == null || recovery.result != null) return original
        val interrupted = original.recoverInterrupted()
        try {
            recovery.save(original, interrupted) { write(it, profile) }
        } catch (_: Exception) {
            // Keep this snapshot available for export and an explicit save.
        }
        return interrupted
    }

    @Synchronized
    fun commit(before: SummaryBenchmarkCampaign, result: SummaryBenchmarkCampaign, profile: SummaryBenchmarkProfile) =
        recovery.save(before, result) { write(it, profile) }

    @Synchronized
    fun retrySave(id: String, profile: SummaryBenchmarkProfile) =
        recovery.retry(read(id, profile)) { write(it, profile) }

    @Synchronized
    fun create(campaign: SummaryBenchmarkCampaign, profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
        require(recovery.result == null && ids().size < BENCHMARK_MAX_CAMPAIGNS)
        check(root.isDirectory || root.mkdirs())
        val folder = directory(campaign.id)
        check(folder.mkdir())
        try {
            write(campaign, profile)
        } catch (failure: Exception) {
            // A failed readback can follow a successful rename. Remove
            // only an empty reservation. Keep uncertain files visible.
            folder.delete()
            throw failure
        }
        return campaign
    }

    @Synchronized
    fun read(id: String, profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
        val file = journal(id)
        val raw = file.openRead().use { it.readNBytes(JOURNAL_LIMIT + 1) }
        require(raw.size <= JOURNAL_LIMIT)
        return SummaryBenchmarkCampaign.parse(raw.decodeToString(throwOnInvalidSequence = true), profile).also { require(it.id == id) }
    }

    @Synchronized
    fun write(campaign: SummaryBenchmarkCampaign, profile: SummaryBenchmarkProfile) {
        campaign.validate(profile)
        val bytes = campaign.storageJson().toString().toByteArray(Charsets.UTF_8)
        require(bytes.size <= JOURNAL_LIMIT)
        val file = journal(campaign.id)
        writeAtomic(file, bytes)
        // AtomicFile reports some platform rename/fsync errors through logs.
        // Confirm that the committed bytes match before entering a native call.
        check(file.openRead().use { it.readNBytes(JOURNAL_LIMIT + 1) }.contentEquals(bytes))
    }

    @Synchronized
    fun recover(id: String, profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
        check(recovery.result == null)
        return snapshot(id, profile).also { check(recovery.result == null) }
    }

    @Synchronized
    fun saveReply(id: String, attempt: BenchmarkAttempt, reply: String) {
        val bytes = reply.toByteArray(Charsets.UTF_8)
        require(bytes.size <= REPLY_LIMIT)
        val file = replyFile(id, attempt)
        check(file.parentFile!!.isDirectory || file.parentFile!!.mkdir())
        writeAtomic(AtomicFile(file), bytes)
    }

    @Synchronized
    fun readReply(id: String, attempt: BenchmarkAttempt): String? {
        val file = replyFile(id, attempt)
        if (!file.isFile) return null
        return AtomicFile(file).openRead().use { it.readNBytes(REPLY_LIMIT + 1) }
            .takeIf { it.size <= REPLY_LIMIT }?.toString(Charsets.UTF_8)
    }

    @Synchronized
    fun confirmedAbsent(id: String): Boolean = validCampaignId(id) && recovery.result?.id != id &&
        Files.isDirectory(root.toPath(), LinkOption.NOFOLLOW_LINKS) &&
        Files.notExists(File(root, id).toPath(), LinkOption.NOFOLLOW_LINKS)

    @Synchronized
    fun delete(id: String) {
        require(!SummaryBenchmarkLauncher.active)
        val folder = directory(id)
        require(Files.isDirectory(folder.toPath(), LinkOption.NOFOLLOW_LINKS))
        checkNotNull(retainedBenchmarkBytes(folder))
        check(folder.deleteRecursively())
        recovery.forget(id)
    }

    private fun directory(id: String): File {
        require(validCampaignId(id))
        return File(root, id).also { check(it.canonicalFile.parentFile == root.canonicalFile && it.canonicalFile.name == id) }
    }

    private fun journal(id: String): AtomicFile = AtomicFile(File(directory(id), "campaign.json"))

    private fun replyFile(id: String, attempt: BenchmarkAttempt): File = File(
        File(directory(id), "replies"), "${attempt.cell.number}-${attempt.attemptNumber}.txt",
    )

    private fun writeAtomic(file: AtomicFile, bytes: ByteArray) {
        val output = file.startWrite()
        try {
            output.write(bytes)
            file.finishWrite(output)
        } catch (failure: Exception) {
            file.failWrite(output)
            throw failure
        }
    }

    companion object {
        @Volatile private var instance: SummaryBenchmarkStorage? = null
        fun get(context: Context): SummaryBenchmarkStorage = instance ?: synchronized(this) {
            instance ?: SummaryBenchmarkStorage(context).also { instance = it }
        }
    }
}
