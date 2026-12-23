package com.trollm.app

import android.app.ActivityManager
import android.content.Context
import android.os.Build
import android.os.Process
import android.util.AtomicFile
import java.io.File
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
    return SummaryBenchmarkDevice(Build.VERSION.SDK_INT, abi, roundedRam)
}

/** A process can die between reserving the directory and committing the
 * first journal. Keep every ID visible and counted, even if its current
 * contents are unreadable. A read error is never authority to erase it. */
internal data class SummaryBenchmarkHistory(
    val campaigns: List<SummaryBenchmarkCampaign>,
    val unreadable: List<String>,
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

/** No shared model files are owned by this journal. Deleting a campaign only
 * removes that campaign's local measurements and optional replies. */
internal class SummaryBenchmarkStorage private constructor(context: Context) {
    private val root = File(context.applicationContext.filesDir, "trollm/summary-benchmark")

    @Synchronized
    fun ids(): List<String> = if (root.isDirectory) {
        root.listFiles().orEmpty().filter { it.isDirectory && validCampaignId(it.name) }
            .sortedByDescending { File(it, "campaign.json").lastModified() }.map { it.name }
    } else emptyList()

    @Synchronized
    fun create(campaign: SummaryBenchmarkCampaign, profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
        require(ids().size < BENCHMARK_MAX_CAMPAIGNS)
        check(root.isDirectory || root.mkdirs())
        val folder = directory(campaign.id)
        check(folder.mkdir())
        try {
            write(campaign, profile)
        } catch (failure: Exception) {
            folder.deleteRecursively()
            throw failure
        }
        return campaign
    }

    @Synchronized
    fun read(id: String, profile: SummaryBenchmarkProfile): SummaryBenchmarkCampaign {
        val file = journal(id)
        val raw = file.openRead().use { it.readNBytes(JOURNAL_LIMIT + 1) }
        require(raw.size <= JOURNAL_LIMIT)
        return SummaryBenchmarkCampaign.parse(raw.toString(Charsets.UTF_8), profile).also { require(it.id == id) }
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
        val campaign = read(id, profile)
        val recovered = campaign.recoverInterrupted()
        if (recovered != campaign) write(recovered, profile)
        return recovered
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
    fun delete(id: String) {
        require(!SummaryBenchmarkLauncher.active)
        val folder = directory(id)
        require(folder.isDirectory)
        check(folder.deleteRecursively())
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
