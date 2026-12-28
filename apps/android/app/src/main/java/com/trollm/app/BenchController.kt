package com.trollm.app

import android.content.Context
import java.io.IOException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

internal fun matchesBenchReturn(login: BenchAuthorization?, link: String, now: Long): Boolean =
    login != null && runCatching { login.code(link, now) }.isSuccess

/** A late browser return cannot replace a live editor or another draft.
 * If another page is active the result waits in the benchmark controller. */
internal fun mayNavigateToBench(page: AppPage, restricted: Boolean, busy: Boolean): Boolean =
    page == AppPage.LIBRARY && !restricted && !busy

internal enum class BenchAction { OPEN, SIGN_IN, SEND, RECEIPT, CLOSE }

internal data class BenchScreenState(
    val open: Boolean = false,
    val review: BenchReview? = null,
    val account: BenchAccount? = null,
    val transfer: BenchTransfer? = null,
    val waitingForBrowser: Boolean = false,
    val action: BenchAction? = null,
    val issue: BenchIssue? = null,
) {
    val busy get() = action != null
    val wrongAccount get() = transfer != null && account != null && transfer.owner != account.token.owner
    val canCheckReceipt get() = open && !waitingForBrowser && !busy && account != null && !wrongAccount &&
        review != null && (transfer?.pending != null || transfer?.receipt != null)
    val canSend get() = open && !waitingForBrowser && review != null && !busy &&
        account?.right == BenchRight.GRANTED && !wrongAccount &&
        transfer?.pending == null && transfer?.receipt?.sha256 != review.selection.sha256 &&
        issue !in setOf(BenchIssue.AUTH, BenchIssue.STORAGE, BenchIssue.CHANGED, BenchIssue.WRONG_ACCOUNT,
            BenchIssue.UNCONFIRMED, BenchIssue.REJECTED)
}

/** One process-wide owner survives activity recreation. An app restart can
 * restore the selected revision and pending receipt, never a bearer token or
 * authority to continue a transfer. Only explicit UI gestures call send. */
internal class BenchController private constructor(private val app: Context) {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val serial = Mutex()
    private val mutable = MutableStateFlow(BenchScreenState())
    val state = mutable.asStateFlow()
    private val navigation = MutableStateFlow(false)
    val returnRequested = navigation.asStateFlow()
    fun consumeReturn() { navigation.value = false }

    private var expiry: Job? = null
    private val client: BenchContribution by lazy {
        try {
            BenchContribution(
                BenchVisitCustody(app.noBackupFilesDir.resolve("bench-visit"), BenchEncryptedStore(app)),
                BenchHttps(),
            )
        } catch (_: Exception) {
            throw BenchFailure(BenchIssue.STORAGE)
        }
    }

    private fun read(selection: BenchSelection): SummaryBenchmarkCampaign {
        val profile = SummaryBenchmarkProfile.parse(RuntimeHolder.get(app).summaryBenchmarkProfileJson())
        val campaign = SummaryBenchmarkStorage.get(app).read(selection.campaignId, profile)
        if (campaign.pending != null || SummaryBenchmarkLauncher.active) throw BenchFailure(BenchIssue.CHANGED)
        return campaign
    }

    private fun restoreReview(selection: BenchSelection?): BenchReview? = selection?.let {
        val review = try {
            BenchReview(read(it))
        } catch (_: Exception) {
            throw BenchFailure(BenchIssue.CHANGED)
        }
        if (review.selection != it) throw BenchFailure(BenchIssue.CHANGED)
        review
    }

    private fun finish(result: BenchScreenState) {
        expiry?.cancel()
        val account = result.account
        val remaining = account?.token?.secondsLeft(System.currentTimeMillis() / 1_000) ?: 0L
        if (remaining == 0L) {
            mutable.value = result.copy(action = null, account = null)
            return
        }
        mutable.value = result.copy(action = null)
        expiry = scope.launch {
            delay(remaining * 1_000L)
            val current = mutable.value
            // A send that is already running still needs to record its
            // outcome. It checks the clock again before uploading.
            if (!current.busy && current.account === account) mutable.value = current.copy(account = null)
        }
    }

    private fun operate(
        action: BenchAction,
        block: suspend (BenchScreenState) -> BenchScreenState,
    ) {
        // Synchronously reserve the operation on the UI dispatcher. Duplicate
        // taps cannot queue a second send behind the first.
        if (mutable.value.busy) return
        val before = mutable.value
        mutable.value = before.copy(action = action, issue = null)
        scope.launch {
            val result = try {
                withContext(Dispatchers.IO) { serial.withLock { block(before) } }
            } catch (failure: Exception) {
                val issue = when (failure) {
                    is BenchFailure -> failure.issue
                    is IOException -> BenchIssue.NETWORK
                    else -> BenchIssue.STORAGE
                }
                val transfer = before.review?.let { review ->
                    withContext(Dispatchers.IO) {
                        runCatching { client.transfer(review.selection.campaignId) }.getOrNull()
                    }
                }
                before.copy(
                    open = true, issue = issue, transfer = transfer ?: before.transfer,
                    account = before.account.takeUnless {
                        action == BenchAction.SIGN_IN || issue == BenchIssue.AUTH || issue == BenchIssue.REJECTED
                    },
                    waitingForBrowser = false,
                )
            }
            finish(result)
        }
    }

    fun restore() {
        if (mutable.value.open || mutable.value.busy) return
        operate(BenchAction.OPEN) { before ->
            if (!BenchEncryptedStore.present(app)) return@operate before
            client.forgetMissing(SummaryBenchmarkStorage.get(app)::confirmedAbsent)
            val visit = client.visit() ?: return@operate before
            val review = restoreReview(visit.selection)
            val expired = visit.login?.live(System.currentTimeMillis() / 1_000) == false
            if (expired) client.select(visit.selection)
            BenchScreenState(open = true, review = review, transfer = visit.selection?.let { client.transfer(it.campaignId) },
                waitingForBrowser = visit.login != null && !expired, issue = if (expired) BenchIssue.AUTH else null)
        }
    }

    fun open(campaign: SummaryBenchmarkCampaign? = null) {
        operate(BenchAction.OPEN) { before ->
            val review = campaign?.let(::BenchReview)
            try {
                client.select(review?.selection)
                BenchScreenState(open = true, review = review, account = before.account,
                    transfer = campaign?.let { client.transfer(it.id) })
            } catch (_: Exception) {
                // Comparing local results and reading their exact fields
                // must work even if encrypted account storage is unavailable.
                BenchScreenState(open = true, review = review, issue = BenchIssue.STORAGE)
            }
        }
    }

    fun signIn(context: Context) {
        if (!mutable.value.open) return
        operate(BenchAction.SIGN_IN) { before ->
            if (!hasBenchReturn(context)) throw BenchFailure(BenchIssue.NO_LINK)
            val url = client.begin(before.review?.selection)
            try {
                withContext(Dispatchers.Main) { openBenchBrowser(context, url) }
            } catch (failure: Exception) {
                client.select(before.review?.selection)
                throw failure
            }
            before.copy(account = null, issue = null, waitingForBrowser = true)
        }
    }

    fun returnFromBrowser(link: String) {
        // The visit may still be restoring when Android delivers onNewIntent.
        // Wait only for that handoff, never queue behind a transfer or close.
        if (mutable.value.action in listOf(BenchAction.OPEN, BenchAction.SIGN_IN)) {
            scope.launch {
                state.first { !it.busy }
                acceptReturn(link)
            }
        } else {
            acceptReturn(link)
        }
    }

    private fun acceptReturn(link: String) {
        operate(BenchAction.SIGN_IN) { before ->
            if (!BenchEncryptedStore.present(app)) return@operate before
            val visit = client.visit() ?: return@operate before
            // Treat a matching denial as a return. Unrelated, expired,
            // cancelled and already-consumed links do not navigate.
            if (!matchesBenchReturn(visit.login, link, System.currentTimeMillis() / 1_000)) return@operate before
            if (!hasBenchReturn(app)) return@operate before.copy(issue = BenchIssue.NO_LINK)
            navigation.value = true
            val review = restoreReview(visit.selection)
            val transfer = visit.selection?.let { client.transfer(it.campaignId) }
            val restored = BenchScreenState(open = true, review = review, transfer = transfer)
            try {
                restored.copy(account = client.accept(link))
            } catch (failure: BenchFailure) {
                restored.copy(issue = failure.issue)
            } catch (_: Exception) {
                restored.copy(issue = BenchIssue.NETWORK)
            }
        }
    }

    fun send() {
        if (!mutable.value.canSend) return
        operate(BenchAction.SEND) { before ->
            val review = checkNotNull(before.review)
            client.send(checkNotNull(before.account), review) { read(review.selection) }
            before.copy(transfer = client.transfer(review.selection.campaignId), issue = null)
        }
    }

    fun reconcile() {
        if (!mutable.value.canCheckReceipt) return
        operate(BenchAction.RECEIPT) { before ->
            val selected = checkNotNull(before.review).selection
            client.reconcile(checkNotNull(before.account), selected)
            before.copy(transfer = client.transfer(selected.campaignId), issue = null)
        }
    }

    fun close() {
        operate(BenchAction.CLOSE) { before ->
            // Storage failure must never trap the user in a sign-in screen.
            navigation.value = false
            val cleared = runCatching { client.close() }.isSuccess
            BenchScreenState(
                account = before.account?.takeIf { cleared && it.token.live(System.currentTimeMillis() / 1_000) },
                issue = if (cleared) null else BenchIssue.STORAGE,
            )
        }
    }

    suspend fun deleteCampaign(id: String) = withContext(NonCancellable + Dispatchers.IO) {
        serial.withLock {
            val storage = SummaryBenchmarkStorage.get(app)
            checkNotNull(SummaryBenchmarkLauncher.whenIdle { storage.delete(id); true })
            // Activity recreation must not cancel the second half. If the
            // process dies, restore() reconciles the surviving records.
            if (BenchEncryptedStore.present(app)) client.forget(id)
        }
    }

    companion object {
        @Volatile private var instance: BenchController? = null
        fun get(context: Context) = instance ?: synchronized(this) {
            instance ?: BenchController(context.applicationContext).also { instance = it }
        }
    }
}
