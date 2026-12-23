package com.trollm.app.ui

import com.trollm.app.R
import com.trollm.app.nativeString

import com.trollm.app.catchingOperation

internal sealed interface DiagnosticArchiveListing<out T> {
    data object Loading : DiagnosticArchiveListing<Nothing>
    data object InProgress : DiagnosticArchiveListing<Nothing>
    data object Failed : DiagnosticArchiveListing<Nothing>
    data class Ready<T>(val archives: List<T>) : DiagnosticArchiveListing<T>
}

internal fun <T> loadDiagnosticArchiveListing(
    workerActive: Boolean?,
    isActiveRefusal: (Throwable) -> Boolean,
    listArchives: () -> List<T>,
): DiagnosticArchiveListing<T> {
    if (workerActive == null) return DiagnosticArchiveListing.Loading
    if (workerActive) return DiagnosticArchiveListing.InProgress
    val initial = catchingOperation(listArchives)
    if (initial.exceptionOrNull()?.let(isActiveRefusal) != true) {
        return initial.fold({ DiagnosticArchiveListing.Ready(it) }, { DiagnosticArchiveListing.Failed })
    }
    // Resume can win the native listing lock before the next screen observation.
    // Try once in case that worker has already stopped.
    return catchingOperation(listArchives).fold(
        { DiagnosticArchiveListing.Ready(it) },
        { if (isActiveRefusal(it)) DiagnosticArchiveListing.InProgress else DiagnosticArchiveListing.Failed },
    )
}

internal fun diagnosticArchiveMessages(
    listing: DiagnosticArchiveListing<*>,
    captureKnown: Boolean,
    actionFeedback: String?,
): List<String> = listOfNotNull(
    when (listing) {
        DiagnosticArchiveListing.InProgress -> if (captureKnown)
            nativeString(R.string.detailed_archive_files_are_available_when_the, english = "Detailed archive files are available when the run pauses or ends.") else null
        DiagnosticArchiveListing.Failed -> nativeString(R.string.could_not_list_detailed_archive_files, english = "Could not list detailed archive files.")
        else -> null
    },
    actionFeedback,
)
