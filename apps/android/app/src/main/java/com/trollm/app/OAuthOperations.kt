package com.trollm.app

import java.io.IOException
import java.net.SocketTimeoutException
import java.util.concurrent.TimeoutException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext

/** Fixed, process-local diagnostics. Never include SDK responses or credential text. */
enum class OAuthProblem(val message: String) {
    NETWORK("OAuth could not reach the sign-in server. Check the connection and try again."),
    TIMEOUT("OAuth timed out. Try again."),
    CANCELLED("OAuth was cancelled."),
    RECONNECT("Sign in again to reconnect this account."),
    STORAGE("OAuth credentials could not be saved or read. Try again."),
    CONFIGURATION("OAuth configuration is unavailable or invalid."),
    FAILED("OAuth could not finish. Try again.");

    internal val displayText: NativeMessage get() = when (this) {
        NETWORK -> nativeMessage(R.string.oauth_could_not_reach_the_sign_in, english = "OAuth could not reach the sign-in server. Check the connection and try again.")
        TIMEOUT -> nativeMessage(R.string.oauth_timed_out_try_again, english = "OAuth timed out. Try again.")
        CANCELLED -> nativeMessage(R.string.oauth_was_cancelled, english = "OAuth was cancelled.")
        RECONNECT -> nativeMessage(R.string.sign_in_again_to_reconnect_this_account, english = "Sign in again to reconnect this account.")
        STORAGE -> nativeMessage(R.string.oauth_credentials_could_not_be_saved_or, english = "OAuth credentials could not be saved or read. Try again.")
        CONFIGURATION -> nativeMessage(R.string.oauth_configuration_is_unavailable_or_invalid, english = "OAuth configuration is unavailable or invalid.")
        FAILED -> nativeMessage(R.string.oauth_could_not_finish_try_again, english = "OAuth could not finish. Try again.")
    }

    val displayMessage: String get() = displayText.text()
}

/** No raw exception cause, response body, state, endpoint or token is retained. */
class OAuthProblemException(val problem: OAuthProblem) : Exception(problem.message)

fun classifyOAuthProblem(error: Throwable): OAuthProblem = when (error) {
    is CancellationException -> throw error
    is OAuthProblemException -> error.problem
    is SocketTimeoutException, is TimeoutException -> OAuthProblem.TIMEOUT
    is InterruptedException -> OAuthProblem.CANCELLED
    is IOException -> OAuthProblem.NETWORK
    else -> OAuthProblem.FAILED
}

private fun safeOAuthFailure(error: Exception): Exception =
    if (error is CancellationException) error else OAuthProblemException(classifyOAuthProblem(error))

/** Cleanup cannot replace a primary cancellation or expose a storage exception. */
private suspend fun cleanOAuth(
    primary: Exception?,
    dispatcher: CoroutineDispatcher,
    cleanup: () -> Unit,
) {
    try {
        withContext(NonCancellable + dispatcher) { cleanup() }
    } catch (cancelled: CancellationException) {
        // Cleanup itself is protected, but delivery back to the caller can be
        // cancelled after its side effects completed. This is not storage IO.
        throw (primary as? CancellationException ?: cancelled)
    } catch (_: Exception) {
        val safe = OAuthProblemException(OAuthProblem.STORAGE)
        if (primary == null) throw safe
        primary.addSuppressed(safe)
    }
}

/** Complete/exchange callers supply an exact-grant, pending-only cleanup action. */
suspend fun <T> withOAuthCleanup(
    dispatcher: CoroutineDispatcher = Dispatchers.IO,
    cleanup: () -> Unit,
    action: suspend () -> T,
): T {
    var primary: Exception? = null
    try {
        return action()
    } catch (error: Exception) {
        val safe = safeOAuthFailure(error)
        primary = safe
        throw safe
    } finally {
        cleanOAuth(primary, dispatcher, cleanup)
        // Fast cleanup can finish before withContext suspends, skipping its
        // cancellation check on resumption. Preserve any primary exception.
        if (primary == null) currentCoroutineContext().ensureActive()
    }
}

/** Capture ownership on the committing dispatcher, before cancellation at delivery. */
suspend fun <T> withPendingOAuthGrant(
    begin: () -> OAuthGrant,
    invalidate: (OAuthGrant) -> Unit,
    dispatcher: CoroutineDispatcher = Dispatchers.IO,
    action: suspend (OAuthGrant) -> T,
): T {
    var owned: OAuthGrant? = null
    try {
        val grant = withContext(dispatcher) { begin().also { owned = it } }
        return action(grant)
    } catch (error: Exception) {
        val safe = safeOAuthFailure(error)
        cleanOAuth(safe, dispatcher) { owned?.let(invalidate) }
        throw safe
    }
}
