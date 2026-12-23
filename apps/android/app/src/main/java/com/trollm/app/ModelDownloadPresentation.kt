package com.trollm.app

import java.util.Locale

/** Decimal units match model publishers; presentation never changes saved byte counts. */
fun modelByteSize(bytes: Long): String {
    val count = bytes.coerceAtLeast(0)
    val units = arrayOf("B", "kB", "MB", "GB", "TB", "PB", "EB")
    var value = count.toDouble()
    var unit = 0
    while (value >= 1000 && unit < units.lastIndex) {
        value /= 1000
        unit++
    }
    if (unit == 0) return "$count B"
    val decimals = if (value >= 100) 0 else if (value >= 10) 1 else 2
    return String.format(Locale.ROOT, "%.${decimals}f %s", value, units[unit])
}

/** Null means no usable expected total. Double avoids Long overflow. */
fun modelDownloadFraction(downloaded: Long, total: Long): Float? =
    if (total <= 0) null else (downloaded.coerceAtLeast(0).toDouble() / total.toDouble()).coerceIn(0.0, 1.0).toFloat()

fun modelDownloadPercent(downloaded: Long, total: Long): Int? = when {
    total <= 0 -> null
    downloaded >= total -> 100
    // Floating-point rounding must not label an incomplete transfer as 100%.
    else -> ((downloaded.coerceAtLeast(0).toDouble() / total.toDouble()) * 100).toInt().coerceIn(0, 99)
}

/** Saturate unexpected oversized aggregates instead of displaying a negative total. */
fun modelDownloadTotal(sizes: Iterable<Long>): Long = sizes.fold(0L) { total, size ->
    val positive = size.coerceAtLeast(0)
    if (positive > Long.MAX_VALUE - total) Long.MAX_VALUE else total + positive
}


internal const val MODEL_SPACE_HEADROOM = 256L * 1024 * 1024

/** Display the next file's admission threshold separately from the total transfer. */
internal fun modelNextFileFreeSpace(size: Long): Long =
    modelDownloadTotal(listOf(size, MODEL_SPACE_HEADROOM))

enum class ModelTransferPhase { QUEUED, WAITING_FOR_NETWORK, PAUSED, TRANSFERRING }

/** Existing downloads retain their original stable error text. Localize recognized app-owned errors on display. */
internal fun modelDownloadErrorText(message: String): String = when (message) {
    "Previous model download failed verification or transfer. Retry from its setup screen." -> nativeString(R.string.previous_model_download_failed_verification_or_transfer, english = "Previous model download failed verification or transfer. Retry from its setup screen.")
    "Downloaded model failed size/checksum verification or installation. Retry the download." -> nativeString(R.string.downloaded_model_failed_size_checksum_verification_or, english = "Downloaded model failed size/checksum verification or installation. Retry the download.")
    "Download is no longer available. Retry." -> nativeString(R.string.download_is_no_longer_available_retry, english = "Download is no longer available. Retry.")
    "Could not verify or access this model. Check available storage and retry." -> nativeString(R.string.could_not_verify_or_access_this_model, english = "Could not verify or access this model. Check available storage and retry.")
    "Could not start the download." -> nativeString(R.string.could_not_start_the_download, english = "Could not start the download.")
    "Could not start the model download. Check storage and retry." -> nativeString(R.string.could_not_start_the_model_download_check, english = "Could not start the model download. Check storage and retry.")
    "Too many download records to reconcile safely." -> nativeString(R.string.too_many_download_records_to_reconcile_safely, english = "Too many download records to reconcile safely.")
    "A pending download has no identifiable destination yet. Try again after Android updates its status." -> nativeString(R.string.a_pending_download_has_no_identifiable_destination, english = "A pending download has no identifiable destination yet. Try again after Android updates its status.")
    "This model requires a local GGUF file." -> nativeString(R.string.this_model_requires_a_local_gguf_file, english = "This model requires a local GGUF file.")
    "Finish or cancel the current model download first." -> nativeString(R.string.finish_or_cancel_the_current_model_download, english = "Finish or cancel the current model download first.")
    "Model storage is unavailable." -> nativeString(R.string.model_storage_is_unavailable, english = "Model storage is unavailable.")
    "Could not remove an incomplete download." -> nativeString(R.string.could_not_remove_an_incomplete_download, english = "Could not remove an incomplete download.")
    "Not enough space: the model size plus 256 MiB free is required." -> nativeString(R.string.not_enough_space_the_model_size_plus, english = "Not enough space: the model size plus 256 MiB free is required.")
    "Could not persist the model download." -> nativeString(R.string.could_not_persist_the_model_download, english = "Could not persist the model download.")
    "Download cancelled. You can retry." -> nativeString(R.string.download_cancelled_you_can_retry, english = "Download cancelled. You can retry.")
    "Could not inspect existing Android downloads." -> nativeString(R.string.could_not_inspect_existing_android_downloads, english = "Could not inspect existing Android downloads.")
    "The downloaded model failed verification. Retry replaces the corrupt download." -> nativeString(R.string.the_downloaded_model_failed_verification_retry_replaces, english = "The downloaded model failed verification. Retry replaces the corrupt download.")
    "Low free space for the remaining download." -> nativeString(R.string.low_free_space_for_the_remaining_download, english = "Low free space for the remaining download.")
    "Existing download has no recorded network policy. Cancel and retry to apply this screen's network choice." -> nativeString(R.string.existing_download_has_no_recorded_network_policy, english = "Existing download has no recorded network policy. Cancel and retry to apply this screen's network choice.")
    "Waiting for Wi-Fi or another unmetered network." -> nativeString(R.string.waiting_for_wi_fi_or_another_unmetered, english = "Waiting for Wi-Fi or another unmetered network.")
    "Download paused; Android will retry." -> nativeString(R.string.download_paused_android_will_retry, english = "Download paused; Android will retry.")
    "Metered data allowed; roaming blocked." -> nativeString(R.string.metered_data_allowed_roaming_blocked, english = "Metered data allowed; roaming blocked.")
    "Wi-Fi or another unmetered network required; roaming blocked." -> nativeString(R.string.wi_fi_or_another_unmetered_network_required, english = "Wi-Fi or another unmetered network required; roaming blocked.")
    "Waiting for a network connection; roaming is blocked." -> nativeString(R.string.waiting_for_a_network_connection_roaming_is, english = "Waiting for a network connection; roaming is blocked.")
    "This flow requires a build with the BitNet I2_S engine." -> nativeString(R.string.this_flow_requires_a_build_with_the, english = "This flow requires a build with the BitNet I2_S engine.")
    "Downloading. Metered data allowed; roaming blocked." ->
        nativeString(R.string.downloading_value, modelDownloadErrorText("Metered data allowed; roaming blocked."), english = "Downloading. %1\$s")
    "Downloading. Wi-Fi or another unmetered network required; roaming blocked." ->
        nativeString(R.string.downloading_value, modelDownloadErrorText("Wi-Fi or another unmetered network required; roaming blocked."), english = "Downloading. %1\$s")
    else -> Regex("""^Download failed \(Android code (-?\d+)\)\. Retry\.$""").matchEntire(message)?.let {
        nativeString(R.string.download_failed_android_code_value_retry, it.groupValues[1], english = "Download failed (Android code %1\$s). Retry.")
    } ?: message
}
