package com.trollm.app.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.trollm.app.BundledStarter
import com.trollm.app.FlowSetup
import com.trollm.app.LibraryFlow
import com.trollm.app.R
import com.trollm.app.RunHistoryEntry
import com.trollm.app.StarterFlows
import com.trollm.app.StatusTone
import com.trollm.app.ToolRecordingZip
import com.trollm.app.UiError
import com.trollm.app.UiOperation
import com.trollm.app.catchingOperation
import com.trollm.app.combineUiErrors
import com.trollm.app.featuredLibraryRun
import com.trollm.app.flowSetupOverrideStore
import com.trollm.app.historyEntries
import com.trollm.app.libraryFlows
import com.trollm.app.operationError
import java.text.DateFormat
import java.util.Date
import kotlin.coroutines.EmptyCoroutineContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import uniffi.trollm_uniffi.PersonalRevision
import uniffi.trollm_uniffi.PersonalLibraryIssue
import kotlinx.coroutines.withContext
import uniffi.trollm_uniffi.FlowInfo
import uniffi.trollm_uniffi.RunSummaryInfo
import uniffi.trollm_uniffi.TrollmRuntime

/** Installed flows and passive summaries of retained runs. */
@Composable
internal fun FlowListScreen(
    runtime: TrollmRuntime,
    themeMode: ThemeMode,
    onChooseTheme: (ThemeMode) -> Unit,
    runIds: List<String>,
    onOpenRun: (String) -> Unit,
    onRunFlow: (FlowInfo) -> Unit,
    onInstall: () -> Unit,
    onConnections: () -> Unit,
    onMoray: () -> Unit = {},
    onGenieProfile: (() -> Unit)? = null,
    onSingleFlow: (() -> Unit)? = null,
    onFrozenReplay: (() -> Unit)? = null,
    onCreateFlow: (() -> Unit)? = null,
    onPersonalWorkspace: (() -> Unit)? = null,
    onEditRevision: ((String, String) -> Unit)? = null,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    var flowsLoading by remember { mutableStateOf(true) }
    var flowsLoaded by remember { mutableStateOf(false) }
    var historyLoading by remember(runIds) { mutableStateOf(true) }
    var catalog by remember { mutableStateOf<List<LibraryFlow>>(emptyList()) }
    var revisions by remember { mutableStateOf<List<PersonalRevision>>(emptyList()) }
    var libraryIssues by remember { mutableStateOf<List<PersonalLibraryIssue>>(emptyList()) }
    var exportRevision by remember { mutableStateOf<PersonalRevision?>(null) }
    var recoveryBusy by remember { mutableStateOf(false) }
    var recoveryMessage by remember { mutableStateOf<String?>(null) }
    var revisionDialog by remember { mutableStateOf<String?>(null) }
    val revisionScope = rememberCoroutineScope()
    var selecting by remember { mutableStateOf(false) }
    val activeCatalog = remember(catalog, revisions) {
        val hidden = revisions.filterNot { it.active }.map { it.flowSha256 }.toSet()
        catalog.filterNot { it.flow.sha256 in hidden }
    }
    val titles = remember(catalog) { catalog.associate { entry -> entry.flow.sha256 to entry.title } }
    var summaries by remember { mutableStateOf<Map<String, RunSummaryInfo>>(emptyMap()) }
    var error by remember { mutableStateOf<UiError?>(null) }
    var historyErrors by remember { mutableStateOf<Map<String, UiError>>(emptyMap()) }
    var details by remember { mutableStateOf<LibraryDetails?>(null) }
    var showDataInfo by remember { mutableStateOf(false) }
    var showAbout by remember { mutableStateOf(false) }
    val history = remember(runIds, summaries, titles) { historyEntries(runIds, summaries, titles) }
    val currentRun = remember(history, summaries) { featuredLibraryRun(history, summaries) }
    val featuredFlow = activeCatalog.firstOrNull { it.starter == BundledStarter.TEXT_SUMMARY }.takeIf { currentRun == null }
    val otherFlows = activeCatalog.filterNot { it == featuredFlow }
    val pastRuns = history.filterNot { it.id == currentRun?.id }
    val dateFormat = remember { DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT) }

    val saveRecovery = rememberLauncherForActivityResult(remember { CreateLocalEvidenceDocument("application/x-tar") }) { uri ->
        val selected = exportRevision
        exportRevision = null
        if (uri != null && selected == null) {
            val appContext = context.applicationContext
            Dispatchers.IO.dispatch(EmptyCoroutineContext, Runnable { ToolRecordingZip.removeIncompleteDestination(appContext, uri) })
            recoveryMessage = "The revision save could not continue after reopening. Select the revision and save again."
        }
        if (uri != null && selected != null) {
            recoveryBusy = true
            revisionScope.launch {
                val result = catchingOperation {
                    withContext(Dispatchers.IO) {
                        var complete = false
                        try {
                            val bytes = runtime.readPersonalBundle(selected.flowSha256, selected.installationSha256)
                            checkNotNull(context.contentResolver.openOutputStream(uri, "wt")).use { it.write(bytes) }
                            complete = true
                        } finally { if (!complete) ToolRecordingZip.removeIncompleteDestination(context, uri) }
                    }
                }
                recoveryMessage = if (result.isSuccess) "Verified revision saved." else "The revision could not be recovered. Keep the original installed data."
                recoveryBusy = false
            }
        }
    }

    LaunchedEffect(runtime) {
        val installation = StarterFlows.ensureInstalled(context, runtime)
        val setupErrors = mutableListOf<UiError>()
        val listingError = catchingOperation {
            val (entries, choices, issues) = withContext(Dispatchers.IO) {
                val overrideStore = flowSetupOverrideStore(context)
                val flows = runtime.listFlows()
                val defaults = mutableMapOf<String, FlowSetup?>()
                val effective = mutableMapOf<String, FlowSetup?>()
                for (flow in flows) {
                    val setup = catchingOperation { runtime.flowSetup(flow.sha256)?.let { FlowSetup.parse(it) } }
                        .onFailure { setupErrors += operationError(UiOperation.LOAD_SETUP, it) }
                        .getOrNull()
                    defaults[flow.sha256] = setup
                    effective[flow.sha256] = setup?.let {
                        // Invalid overrides block preparation, so avoid a stale cost claim.
                        catchingOperation { overrideStore.load(flow.sha256, it) }.getOrNull()
                    }
                }
                Triple(libraryFlows(flows, defaults, effective, installation.verified), runtime.personalRevisions(),
                    catchingOperation { runtime.personalLibraryIssues() }.getOrDefault(emptyList()))
            }
            catalog = entries
            revisions = choices
            libraryIssues = issues
            flowsLoaded = true
        }.exceptionOrNull()
        error = combineUiErrors(
            listingError?.let { operationError(UiOperation.LOAD_FLOWS, it) },
            *(installation.errors + setupErrors).toTypedArray(),
        )
        flowsLoading = false
    }

    suspend fun readSummaries(ids: Collection<String>): Map<String, RunSummaryInfo> {
        val failures = mutableMapOf<String, UiError>()
        val result = withContext(Dispatchers.IO) {
            ids.mapNotNull { id ->
                catchingOperation { runtime.runSummary(id) }
                    .onFailure { failure ->
                        val diagnostic = operationError(UiOperation.READ_HISTORY, failure)
                        failures[id] = diagnostic.copy(details = "Run $id\n${diagnostic.details.orEmpty()}")
                    }
                    .getOrNull()?.let { id to it }
            }.toMap()
        }
        historyErrors = ((historyErrors - ids.toSet()) + failures).filterKeys { it in runIds }
        return result
    }

    LaunchedEffect(runtime, runIds, lifecycleOwner) {
        lifecycleOwner.lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            // A screen return or foreground transition refreshes every saved row.
            summaries = readSummaries(runIds)
            historyLoading = false
            // While a worker remains live, refresh only its rows. The observer
            // stops with the screen and never tails an event log.
            while (true) {
                val activeIds = summaries.filterValues { it.workerActive }.keys
                if (activeIds.isEmpty()) break
                delay(2_000)
                val refreshed = readSummaries(activeIds)
                summaries = (summaries - activeIds) + refreshed
            }
        }
    }

    revisionDialog?.let { id ->
        val choices = revisions.filter { it.flowId == id }.sortedByDescending { it.version }
        AlertDialog(
            onDismissRequest = { if (!selecting) revisionDialog = null },
            title = { Text("Installed revisions") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text("The active revision appears in your library and receives shared text. Saved runs keep their original revision.")
                    for (revision in choices) {
                        val entry = catalog.firstOrNull { it.flow.sha256 == revision.flowSha256 } ?: continue
                        Text(entry.title, fontWeight = FontWeight.Bold)
                        Text("Version " + revision.version + " · " + revision.installationSha256.take(12) +
                            if (revision.active) " · Active" else "")
                        entry.defaults?.models?.values?.firstOrNull()?.let { Text(it.label) }
                        TextButton(enabled = !selecting, onClick = {
                            revisionDialog = null
                            onRunFlow(entry.flow)
                        }) { Text("Open this revision") }
                        if (onEditRevision != null) TextButton(enabled = !selecting, onClick = {
                            revisionDialog = null
                            onEditRevision(revision.flowSha256, revision.installationSha256)
                        }) { Text("Edit this revision") }
                        if (!revision.active) SecondaryAction("Make active", enabled = !selecting, onClick = {
                            selecting = true
                            revisionScope.launch {
                                catchingOperation {
                                    withContext(Dispatchers.IO) {
                                        runtime.activatePersonalRevision(revision.flowSha256, revision.installationSha256)
                                        runtime.personalRevisions()
                                    }
                                }.onSuccess { revisions = it }.onFailure { error = operationError(UiOperation.LOAD_FLOWS, it) }
                                selecting = false
                                revisionDialog = null
                            }
                        })
                    }
                }
            },
            confirmButton = { TextButton(enabled = !selecting, onClick = { revisionDialog = null }) { Text("Done") } },
        )
    }

    if (showAbout) AboutTrollmDialog { showAbout = false }
    if (showDataInfo) {
        AlertDialog(
            onDismissRequest = { showDataInfo = false },
            title = { Text(stringResource(R.string.data_info_title)) },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(stringResource(R.string.data_info_storage))
                    Text(stringResource(R.string.data_info_connections))
                    Text(stringResource(R.string.data_info_export))
                }
            },
            confirmButton = { TextButton(onClick = { showDataInfo = false }) { Text("Close") } },
        )
    }

    Column(Modifier.fillMaxSize().padding(horizontal = 20.dp)) {
        LibraryToolbar(themeMode, onChooseTheme) {
            ActionMenu("Manage flows", leadingIcon = R.drawable.ic_tune) { dismiss ->
                if (onCreateFlow != null) DropdownMenuItem(
                    text = { Text("Create from example") }, onClick = { dismiss(); onCreateFlow() },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                if (onPersonalWorkspace != null) DropdownMenuItem(
                    text = { Text("Send to phone") }, onClick = { dismiss(); onPersonalWorkspace() },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                DropdownMenuItem(
                    text = { Text("Import flow file") },
                    onClick = {
                        dismiss()
                        onInstall()
                    },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                DropdownMenuItem(
                    text = { Text("Connections") },
                    onClick = {
                        dismiss()
                        onConnections()
                    },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                if (onFrozenReplay != null) DropdownMenuItem(
                    text = { Text("Prompt reruns") },
                    onClick = { dismiss(); onFrozenReplay() },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                if (onSingleFlow != null) DropdownMenuItem(
                    text = { Text("Single-flow mode") },
                    onClick = { dismiss(); onSingleFlow() },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                DropdownMenuItem(
                    text = { Text(stringResource(R.string.data_info_title)) },
                    onClick = { dismiss(); showDataInfo = true },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                DropdownMenuItem(text = { Text("About trollm") }, onClick = { dismiss(); showAbout = true },
                    modifier = Modifier.heightIn(min = 48.dp))
                if (onGenieProfile != null) DropdownMenuItem(
                    text = { Text("Genie device profile") },
                    onClick = { dismiss(); onGenieProfile() },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
                DropdownMenuItem(
                    text = { Text("Moray source") },
                    onClick = {
                        dismiss()
                        onMoray()
                    },
                    modifier = Modifier.heightIn(min = 48.dp),
                )
            }
        }
        LazyColumn(
            modifier = Modifier.weight(1f),
            contentPadding = PaddingValues(top = 12.dp, bottom = 20.dp),
        ) {
            item(key = "library-title") {
                Text("Flow library", style = MaterialTheme.typography.displaySmall,
                    modifier = Modifier.padding(bottom = 12.dp).semantics { heading() })
            }
            if (onCreateFlow != null) item(key = "create-flow") {
                SecondaryAction("Create from example", onClick = onCreateFlow)
            }
            currentRun?.let { entry ->
                item(key = "featured-run") {
                    val cardTone = entry.tone
                    FeaturedCard(
                        kind = stringResource(R.string.library_current_run),
                        glyph = R.drawable.ic_history,
                        title = entry.flowTitle,
                        action = "View run",
                        onOpen = { onOpenRun(entry.id) },
                        onDetails = { details = entry.details(onOpenRun) },
                    ) {
                        StatusBadge(entry.status.removeSuffix(" · Resume"), cardTone)
                        HistoryTime(entry, dateFormat)
                    }
                }
            }
            error?.let { diagnostic -> item { OperationError(diagnostic) } }
            if (libraryIssues.isNotEmpty()) item(key = "recovery") {
                ContentCard {
                    SectionHeading("Personal revision recovery")
                    Text("Some personal revisions need recovery. Other flows and existing run history remain available.")
                    libraryIssues.forEach { issue ->
                        Text("Project ${issue.flowId}")
                        Text(issue.message, style = MaterialTheme.typography.bodySmall)
                        issue.recoverableRevisions.forEach { revision ->
                            SecondaryAction("Save version ${revision.version} · ${revision.installationSha256.take(10)}…",
                                enabled = !recoveryBusy && exportRevision == null,
                                onClick = {
                                    exportRevision = revision
                                    catchingOperation { saveRecovery.launch("recovered-${revision.installationSha256.take(12)}.tar") }
                                        .onFailure { exportRevision = null; recoveryMessage = "The file picker could not open. Try again." }
                                })
                        }
                    }
                }
            }
            recoveryMessage?.let { message -> item { Text(message) } }
            featuredFlow?.let { entry ->
                item(key = "featured-flow") {
                    FeaturedCard(
                        kind = stringResource(R.string.library_starter),
                        glyph = flowGlyph(entry.starter),
                        title = entry.title,
                        description = entry.description,
                        withPortrait = true,
                        action = "Open flow",
                        onOpen = { onRunFlow(entry.flow) },
                        onDetails = { details = entry.details(onRunFlow) },
                    ) { FlowMetadata(entry, textColor = BoardMuted, iconColor = LedLime) }
                }
            }
            if (featuredFlow == null || otherFlows.isNotEmpty()) {
                item {
                    LibrarySection(
                        if (featuredFlow == null) "Installed flows" else "Other installed flows",
                        spaced = currentRun != null || featuredFlow != null,
                        icon = R.drawable.ic_flow_graph,
                    )
                }
            }
            if (flowsLoading) {
                item { LibraryMessage("Loading flows…", announce = true) }
            } else if (flowsLoaded && catalog.isEmpty()) {
                item { LibraryMessage("No installed flows. Use Manage flows to import a flow file.") }
            } else if (!flowsLoaded) {
                item { LibraryMessage("Flows could not be loaded.") }
            }
            items(otherFlows, key = { "flow:${it.flow.sha256}" }) { entry ->
                LibraryRow(
                    title = entry.title,
                    glyph = flowGlyph(entry.starter),
                    onOpenLabel = "Open flow",
                    onOpen = { onRunFlow(entry.flow) },
                    onDetails = { details = entry.details(onRunFlow) },
                ) {
                    entry.description?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
                    FlowMetadata(entry)
                    revisions.firstOrNull { it.active && it.flowSha256 == entry.flow.sha256 }?.let { revision ->
                        TextButton(onClick = { revisionDialog = revision.flowId }) {
                            Text("Version " + revision.version + " · Revisions")
                        }
                    }
                }
            }
            item { LibrarySection("Run history", spaced = true, icon = R.drawable.ic_history) }
            combineUiErrors(*historyErrors.values.toTypedArray())?.let { diagnostic ->
                item { OperationError(diagnostic) }
            }
            if (historyLoading) {
                item { LibraryMessage("Loading run history…", announce = true) }
            } else if (history.isEmpty()) {
                item { LibraryMessage("Your runs appear here after you start a flow.") }
            } else if (pastRuns.isEmpty()) {
                item { LibraryMessage("Your current run is shown above.") }
            }
            items(pastRuns, key = { "run:${it.id}" }) { entry ->
                LibraryRow(
                    title = entry.flowTitle,
                    glyph = R.drawable.ic_history,
                    onOpenLabel = "View run",
                    onOpen = { onOpenRun(entry.id) },
                    onDetails = { details = entry.details(onOpenRun) },
                ) {
                    HistoryTime(entry, dateFormat)
                    StatusBadge(entry.status.removeSuffix(" · Resume"), entry.tone)
                }
            }
        }
    }
    details?.let { selected ->
        AlertDialog(
            onDismissRequest = { details = null },
            title = { Text(selected.title) },
            text = {
                SelectionContainer {
                    Text(
                        selected.metadata,
                        modifier = Modifier.verticalScroll(rememberScrollState()),
                        style = MaterialTheme.typography.bodySmall,
                        fontFamily = FontFamily.Monospace,
                    )
                }
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        details = null
                        selected.onOpen()
                    },
                    modifier = Modifier.heightIn(min = 48.dp),
                ) { Text(selected.openLabel) }
            },
            dismissButton = {
                TextButton(onClick = { details = null }, modifier = Modifier.heightIn(min = 48.dp)) { Text("Done") }
            },
        )
    }
}

private data class LibraryDetails(
    val title: String,
    val metadata: String,
    val openLabel: String,
    val onOpen: () -> Unit,
)

private fun LibraryFlow.details(onOpen: (FlowInfo) -> Unit): LibraryDetails {
    val selected = flow.copy()
    return LibraryDetails(
        title = title,
        metadata = "Version ${selected.version}\nFlow ID: ${selected.id}\nFlow SHA-256: ${selected.sha256}",
        openLabel = "Open flow",
        onOpen = { onOpen(selected) },
    )
}

private fun RunHistoryEntry.details(onOpen: (String) -> Unit) = LibraryDetails(
    title = flowTitle,
    metadata = "Run ID: $id" + (flowId?.let { "\nFlow ID: $it" } ?: ""),
    openLabel = "View run",
    onOpen = { onOpen(id) },
)

@Composable
private fun LibraryToolbar(themeMode: ThemeMode, onChooseTheme: (ThemeMode) -> Unit, actions: @Composable () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(top = 4.dp)) {
        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val brand: @Composable () -> Unit = {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                    BoardGlyph(R.drawable.ic_trollm_signal, Modifier.size(30.dp), tint = MaterialTheme.colorScheme.primary)
                    Text("trollm", style = MaterialTheme.typography.titleLarge,
                        fontFamily = FontFamily.Monospace, fontWeight = FontWeight.Black)
                }
            }
            if (maxWidth < (294 * LocalDensity.current.fontScale.coerceAtLeast(1f)).dp) {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween) {
                        brand()
                        ThemePicker(themeMode, onChooseTheme)
                    }
                    actions()
                }
            } else {
                Row(Modifier.fillMaxWidth().heightIn(min = 52.dp),
                    horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                    brand()
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        ThemePicker(themeMode, onChooseTheme)
                        actions()
                    }
                }
            }
        }
        BoardDivider()
    }
}

@Composable
private fun LibrarySection(title: String, spaced: Boolean, icon: Int) {
    Column(Modifier.padding(top = if (spaced) 24.dp else 0.dp, bottom = 4.dp)) {
        SectionHeading(title, icon = icon)
    }
}

@Composable
private fun LibraryMessage(message: String, announce: Boolean = false) {
    Text(
        message,
        modifier = Modifier.padding(vertical = 8.dp).semantics {
            if (announce) liveRegion = LiveRegionMode.Polite
        },
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

@Composable
private fun FeaturedCard(
    kind: String,
    glyph: Int,
    title: String,
    action: String,
    onOpen: () -> Unit,
    onDetails: () -> Unit,
    description: String? = null,
    withPortrait: Boolean = false,
    content: @Composable () -> Unit,
) {
    Surface(color = BoardInk, contentColor = BoardLabel, shape = MaterialTheme.shapes.extraLarge,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outline)) {
        Column(Modifier.fillMaxWidth().boardTraces().padding(start = 16.dp, end = 16.dp, bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                BoardGlyph(glyph, Modifier.size(18.dp), tint = LedLime)
                Text(kind, style = MaterialTheme.typography.labelMedium, color = LedLime,
                    modifier = Modifier.weight(1f))
                DetailsButton("Details for $title", onDetails)
            }
            BoxWithConstraints(Modifier.fillMaxWidth()) {
                val showArt = withPortrait && maxWidth >= (248 * LocalDensity.current.fontScale.coerceAtLeast(1f)).dp
                val artSize = (maxWidth * 0.38f).coerceIn(84.dp, 142.dp)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                        Text(title, modifier = Modifier.semantics { heading() }, style = MaterialTheme.typography.headlineMedium)
                        description?.let { Text(it, style = MaterialTheme.typography.bodyMedium, color = BoardMuted) }
                    }
                    if (showArt) {
                        Spacer(Modifier.width(8.dp))
                        Image(painterResource(R.drawable.trollm_fuzz), contentDescription = null,
                            modifier = Modifier.size(artSize), contentScale = ContentScale.Fit)
                    }
                }
            }
            content()
            PrimaryAction(action, onClick = onOpen, icon = R.drawable.ic_forward)
        }
    }
}

@Composable
private fun LibraryRow(
    title: String,
    glyph: Int,
    onOpenLabel: String,
    onOpen: () -> Unit,
    onDetails: () -> Unit,
    content: @Composable () -> Unit,
) {
    Surface(
        modifier = Modifier.fillMaxWidth().padding(bottom = 8.dp),
        color = MaterialTheme.colorScheme.surface, shape = MaterialTheme.shapes.medium,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Row(Modifier.fillMaxWidth().padding(end = 4.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(
                Modifier.weight(1f).heightIn(min = 56.dp)
                    .clickable(role = Role.Button, onClickLabel = onOpenLabel, onClick = onOpen)
                    .padding(vertical = 12.dp, horizontal = 16.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    ModuleIcon(glyph)
                    Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                }
                content()
            }
            DetailsButton("Details for $title", onDetails)
        }
    }
}

@Composable
private fun FlowMetadata(
    entry: LibraryFlow,
    textColor: Color = MaterialTheme.colorScheme.onSurfaceVariant,
    iconColor: Color = MaterialTheme.colorScheme.primary,
) {
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        entry.modelRequirement?.let { FlowFact(R.drawable.ic_chip, it, textColor, iconColor) }
        entry.connectionRequirement?.let {
            val icon = if (entry.effective?.connections.isNullOrEmpty()) R.drawable.ic_local else R.drawable.ic_link
            FlowFact(icon, it, textColor, iconColor)
        }
    }
}

@Composable
private fun FlowFact(glyph: Int, text: String, textColor: Color, iconColor: Color) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(7.dp)) {
        BoardGlyph(glyph, Modifier.size(16.dp), tint = iconColor)
        Text(text, style = MaterialTheme.typography.bodySmall, color = textColor)
    }
}

@Composable
private fun HistoryTime(entry: RunHistoryEntry, dateFormat: DateFormat) {
    val time = entry.startedAtMs?.let { "Started ${dateFormat.format(Date(it))}" } ?: "Start time unavailable"
    Text(time, style = MaterialTheme.typography.bodyMedium)
}
