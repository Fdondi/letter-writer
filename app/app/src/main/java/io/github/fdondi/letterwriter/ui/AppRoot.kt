package io.github.fdondi.letterwriter.ui

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.IntentSenderRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material3.Button
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import io.github.fdondi.letterwriter.AppGraph
import io.github.fdondi.letterwriter.BuildConfig
import io.github.fdondi.letterwriter.auth.SignedInUser
import io.github.fdondi.letterwriter.cost.CostSyncState
import io.github.fdondi.letterwriter.data.ProfileMissingException
import io.github.fdondi.letterwriter.ui.common.BusyRow
import io.github.fdondi.letterwriter.ui.common.ErrorText
import io.github.fdondi.letterwriter.ui.common.WarningList
import io.github.fdondi.letterwriter.ui.settings.CostsScreen
import io.github.fdondi.letterwriter.ui.settings.CvScreen
import io.github.fdondi.letterwriter.ui.settings.ExamplesScreen
import io.github.fdondi.letterwriter.ui.settings.InstructionsScreen
import io.github.fdondi.letterwriter.ui.pipeline.HomeScreen
import io.github.fdondi.letterwriter.ui.pipeline.JobStage
import io.github.fdondi.letterwriter.ui.pipeline.PipelineScreen
import io.github.fdondi.letterwriter.data.Opportunity
import io.github.fdondi.letterwriter.pipeline.WorkMode
import io.github.fdondi.letterwriter.pipeline.WorkSession
import androidx.activity.compose.BackHandler
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.runtime.key
import androidx.compose.ui.text.style.TextOverflow
import io.github.fdondi.letterwriter.ui.settings.SettingsScreen
import io.github.fdondi.letterwriter.ui.write.WriteScreen
import io.github.fdondi.letterwriter.ui.write.WriteTab
import kotlinx.coroutines.launch
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults

/** Screens; [inDrawer] ones are in the menu, the two routes are entered from [HOME]. */
private enum class Destination(val title: String, val inDrawer: Boolean = true) {
    HOME("Home"),
    WRITE("New letter", inDrawer = false),
    JOBS("Job pipeline", inDrawer = false),
    CV("CV"),
    EXAMPLES("Previous examples"),
    INSTRUCTIONS("AI instructions"),
    SETTINGS("Settings"),
    COSTS("Costs"),
}

private sealed interface Boot {
    data object Loading : Boot
    data object Ready : Boot
    data class Failed(val message: String) : Boot
}

/** Loads the profile and API keys for [user], then shows the app. */
@Composable
fun SignedInRoot(graph: AppGraph, user: SignedInUser) {
    var attempt by remember { mutableIntStateOf(0) }
    var boot by remember(user.sub) { mutableStateOf<Boot>(Boot.Loading) }
    LaunchedEffect(user.sub, attempt) {
        boot = Boot.Loading
        boot = try {
            graph.profiles.load(user.sub)
            graph.apiKeys.value = graph.profiles.loadApiKeys(user.sub)
            graph.costs.init()
            graph.separateRoutes()
            Boot.Ready
        } catch (e: ProfileMissingException) {
            Boot.Failed(e.message ?: "No profile for this account")
        } catch (e: Exception) {
            Boot.Failed("Could not load your profile: ${e.message ?: e::class.simpleName}")
        }
        // flush() reports failures in its state; it must not end this effect (or the app) by throwing.
        if (boot == Boot.Ready) graph.costs.flush()
    }
    when (val b = boot) {
        Boot.Loading -> Column(Modifier.fillMaxSize().padding(32.dp), verticalArrangement = Arrangement.Center) { BusyRow("Loading your profile") }
        is Boot.Failed -> Column(Modifier.fillMaxSize().padding(32.dp), verticalArrangement = Arrangement.spacedBy(16.dp, Alignment.CenterVertically)) {
            ErrorText(b.message)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { attempt++ }) { Text("Retry") }
                TextButton(onClick = { graph.auth.signOut() }) { Text("Sign out") }
            }
        }
        Boot.Ready -> AppShell(graph, user)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AppShell(graph: AppGraph, user: SignedInUser) {
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    var destination by rememberSaveable { mutableStateOf(Destination.HOME) }
    var stage by rememberSaveable { mutableStateOf(JobStage.READY) }
    // Each route remembers its tab, so going back to it shows its letter where it was left.
    var liveTab by rememberSaveable { mutableIntStateOf(WriteTab.JOB) }
    var batchTab by rememberSaveable { mutableIntStateOf(WriteTab.FINAL) }
    val mode by graph.mode.collectAsState()
    val snackbar = remember { SnackbarHostState() }
    val liveMessage by graph.liveFlow.message.collectAsState()
    val batchMessage by graph.batchFlow.message.collectAsState()
    val batchSession by graph.batchFlow.session.collectAsState()
    val batchLoaded by graph.batchFlow.loaded.collectAsState()
    val shared by graph.incomingShare.collectAsState()
    val fakePaidApis by graph.deviceSettings.fakePaidApis.collectAsState(initial = false)

    LaunchedEffect(liveMessage) {
        val m = liveMessage ?: return@LaunchedEffect
        snackbar.showSnackbar(m)
        graph.liveFlow.dismissMessage()
    }
    LaunchedEffect(batchMessage) {
        val m = batchMessage ?: return@LaunchedEffect
        snackbar.showSnackbar(m)
        graph.batchFlow.dismissMessage()
    }

    fun newLetter() {
        graph.mode.value = WorkMode.LIVE
        destination = Destination.WRITE
    }

    fun showStage(s: JobStage) {
        graph.mode.value = WorkMode.BATCH
        stage = s
        destination = Destination.JOBS
    }

    /** Opens a pipeline job's letter; the letter open before (a job's or the new one) stays as it was. */
    val openJob: suspend (Opportunity, Boolean) -> Unit = { job, reload ->
        val alreadyOpen = graph.batchFlow.store.current()?.opportunityId == job.id
        graph.batchFlow.openOpportunity(job, reload)
        graph.mode.value = WorkMode.BATCH
        stage = JobStage.of(job.status)
        // The paragraph review on the Final tab shows the questions next to the text they are about.
        if (!alreadyOpen || reload) batchTab = WriteTab.FINAL
        destination = Destination.WRITE
    }

    LaunchedEffect(shared) {
        if (shared != null) {
            // A shared posting is a new letter.
            graph.mode.value = WorkMode.LIVE
            destination = Destination.WRITE
            liveTab = WriteTab.JOB
        }
    }
    // A pipeline letter that was discarded or saved away leaves nothing to show: back to its stage.
    LaunchedEffect(mode, destination, batchSession, batchLoaded) {
        if (mode == WorkMode.BATCH && destination == Destination.WRITE && batchLoaded && batchSession == null) {
            // The state flow may lag a job just opened; the store has the last word.
            if (graph.batchFlow.store.current() == null) destination = Destination.JOBS
        }
    }
    BackHandler(enabled = destination != Destination.HOME) {
        destination = if (destination == Destination.WRITE && mode == WorkMode.BATCH) Destination.JOBS else Destination.HOME
    }

    val title = when (destination) {
        Destination.WRITE -> if (mode == WorkMode.BATCH) batchSession?.let { letterTitle(it) } ?: "Pipeline letter" else "New letter"
        Destination.JOBS -> stage.title
        Destination.HOME -> "Letter Writer"
        else -> destination.title
    }

    ModalNavigationDrawer(
        drawerState = drawer,
        drawerContent = {
            ModalDrawerSheet {
                Text(user.email ?: user.displayName.orEmpty(), Modifier.padding(16.dp), style = MaterialTheme.typography.titleSmall)
                for (d in Destination.entries.filter { it.inDrawer }) {
                    NavigationDrawerItem(
                        label = { Text(d.title) },
                        selected = d == destination,
                        onClick = {
                            destination = d
                            scope.launch { drawer.close() }
                        },
                        modifier = Modifier.padding(horizontal = 12.dp),
                    )
                }
                TextButton(onClick = { graph.auth.signOut() }, modifier = Modifier.padding(16.dp)) { Text("Sign out") }
            }
        },
    ) {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = { Text(title, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                    navigationIcon = {
                        if (destination == Destination.WRITE || destination == Destination.JOBS) {
                            IconButton(onClick = {
                                destination = if (destination == Destination.WRITE && mode == WorkMode.BATCH) Destination.JOBS else Destination.HOME
                            }) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back") }
                        } else {
                            IconButton(onClick = { scope.launch { drawer.open() } }) { Icon(Icons.Filled.Menu, contentDescription = "Menu") }
                        }
                    },
                    actions = { AppVersionLabel() },
                )
            },
            snackbarHost = { SnackbarHost(snackbar) },
        ) { padding ->
            Column(Modifier.padding(padding).fillMaxSize()) {
                if (graph.demo) {
                    DemoBanner(onLeave = { graph.auth.signOut() }, modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
                } else if (BuildConfig.DEBUG && fakePaidApis) {
                    WarningList(
                        listOf(
                            "Debug harness is on. Research, drafts, feedback, and rewrites are fixture data labeled [FAKE FIXTURE]. Paid APIs are not called, and this letter will not be saved to your account.",
                        ),
                        Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
                    )
                }
                CrashReportCard(Modifier.padding(horizontal = 16.dp, vertical = 4.dp))
                CostConsentBanner(graph)
                val content = Modifier.fillMaxSize()
                // graph.flow follows the route: everything below re-subscribes when it changes.
                key(mode) {
                    when (destination) {
                        Destination.HOME -> HomeScreen(
                            graph,
                            onNewLetter = ::newLetter,
                            onStage = ::showStage,
                            onOpenJob = openJob,
                            modifier = content,
                        )
                        Destination.WRITE -> WriteScreen(
                            graph,
                            tab = if (mode == WorkMode.BATCH) batchTab else liveTab,
                            onTab = { if (mode == WorkMode.BATCH) batchTab = it else liveTab = it },
                            onSentToPipeline = { destination = Destination.HOME },
                            modifier = content,
                        )
                        Destination.JOBS -> PipelineScreen(graph, stage, onOpenJob = openJob, modifier = content)
                        Destination.CV -> CvScreen(graph, content)
                        Destination.EXAMPLES -> ExamplesScreen(graph, content)
                        Destination.INSTRUCTIONS -> InstructionsScreen(graph, content)
                        Destination.SETTINGS -> SettingsScreen(graph, content)
                        Destination.COSTS -> CostsScreen(graph, content)
                    }
                }
            }
        }
    }
}

private fun letterTitle(s: WorkSession): String? =
    listOf(s.intake.companyName, s.intake.jobTitle).filter { it.isNotBlank() }.joinToString(" — ").ifEmpty { null }

/** Same string the web shows beside the title, from `letter_writer_web/public/app-version.txt` at build time. */
@Composable
private fun AppVersionLabel() {
    Text(
        "v${BuildConfig.VERSION_NAME}",
        modifier = Modifier.padding(end = 16.dp).semantics {
            contentDescription = "Application version ${BuildConfig.VERSION_NAME}"
        },
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
    )
}

/** BigQuery needs a one-time OAuth consent before queued costs can be uploaded. */
@Composable
private fun CostConsentBanner(graph: AppGraph) {
    val state by graph.costs.state.collectAsState()
    val scope = rememberCoroutineScope()
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.StartIntentSenderForResult()) {
        scope.launch { graph.costs.flush() }
    }
    val failed = state as? CostSyncState.Failed ?: return
    val consent = failed.needsConsent ?: return
    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(failed.message, Modifier.weight(1f), style = MaterialTheme.typography.bodySmall)
        TextButton(onClick = { runCatching { launcher.launch(IntentSenderRequest.Builder(consent.intent).build()) } }) { Text("Allow") }
    }
}

@Composable
private fun DemoBanner(onLeave: () -> Unit, modifier: Modifier = Modifier) {
    Card(
        modifier = modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.tertiaryContainer),
    ) {
        Row(
            Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                "Demo mode: made-up account and sample data. Model replies are canned; nothing is sent anywhere.",
                modifier = Modifier.weight(1f),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onTertiaryContainer,
            )
            TextButton(onClick = onLeave) { Text("Leave demo") }
        }
    }
}
