package io.github.fdondi.letterwriter.ui.pipeline

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import io.github.fdondi.letterwriter.AppGraph
import io.github.fdondi.letterwriter.data.Opportunity
import io.github.fdondi.letterwriter.pipeline.VendorFlowEngine
import io.github.fdondi.letterwriter.pipeline.WorkSession
import io.github.fdondi.letterwriter.ui.common.BusyRow
import io.github.fdondi.letterwriter.ui.common.ErrorText
import io.github.fdondi.letterwriter.ui.intake.sendToPipeline
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

/**
 * The start of the app: a new letter written now, or one of the desktop pipeline's stages with
 * how many jobs are in it. Each route keeps its own letter in progress.
 */
@Composable
fun HomeScreen(
    graph: AppGraph,
    onNewLetter: () -> Unit,
    onStage: (JobStage) -> Unit,
    onOpenJob: suspend (Opportunity, Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val user by graph.auth.user.collectAsState()
    val sub = user?.sub ?: return
    var retry by remember { mutableIntStateOf(0) }
    val live by graph.liveFlow.session.collectAsState()
    val inProgress by graph.batchFlow.jobsInProgress.collectAsState(initial = emptySet())
    // Counted when the screen opens and on Refresh: counting is cheap, listing every job is not.
    val load by produceState<HomeLoad>(HomeLoad.Loading, sub, retry, inProgress) {
        value = try {
            val open = inProgress.mapNotNull { graph.opportunities.get(sub, it) }.filter { !JobStage.of(it).quiet }
            HomeLoad.Loaded(stageCounts(graph, sub), open)
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            HomeLoad.Failed("Could not load the job pipeline: ${VendorFlowEngine.describe(e)}")
        }
    }
    val scope = rememberCoroutineScope()
    var adding by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }

    fun run(label: String, block: suspend () -> Unit) {
        busy = label
        error = null
        scope.launch {
            try {
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = VendorFlowEngine.describe(e)
            } finally {
                busy = null
            }
        }
    }

    Column(modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Card(
            onClick = onNewLetter,
            modifier = Modifier.fillMaxWidth(),
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer),
        ) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("New letter", style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.onPrimaryContainer)
                Text(
                    liveLabel(live)?.let { "Continue: $it" } ?: "Paste or share a job posting and write the letter now.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onPrimaryContainer,
                )
            }
        }

        HorizontalDivider(Modifier.padding(vertical = 8.dp))
        Text("Job pipeline", style = MaterialTheme.typography.titleMedium)
        Text(
            "Jobs the desktop proposes from your job alerts, and postings you send it. On its scheduled run " +
                "the desktop rates new postings and drafts the best ones; their letters then appear under Ready.",
            style = MaterialTheme.typography.bodySmall,
        )
        ErrorText(error)
        busy?.let { BusyRow(it) }
        when (val l = load) {
            HomeLoad.Loading -> BusyRow("Loading the job pipeline")
            is HomeLoad.Failed -> {
                ErrorText(l.message)
                TextButton(onClick = { retry++ }) { Text("Try again") }
            }
            is HomeLoad.Loaded -> {
                for (stage in JobStage.entries) {
                    StageRow(stage, l.counts[stage] ?: 0L, onClick = { onStage(stage) })
                }
                TextButton(onClick = { retry++ }) { Text("Refresh") }
                val open = l.open
                if (open.isNotEmpty()) {
                    Text("Letters in progress", style = MaterialTheme.typography.labelLarge, modifier = Modifier.padding(top = 8.dp))
                    for (job in open) {
                        key(job.id) {
                            TextButton(enabled = busy == null, onClick = { run("Opening the letter") { onOpenJob(job, false) } }) {
                                Text(job.displayTitle)
                            }
                        }
                    }
                }
            }
        }
        OutlinedButton(onClick = { adding = true }) { Text("Add a job") }
    }

    if (adding) {
        TextDialog(
            title = "Add a job",
            hint = "Posting text or link",
            confirm = "Send to the desktop",
            onDismiss = { adding = false },
            onConfirm = { text ->
                adding = false
                run("Sending to the desktop") {
                    graph.flow.showMessage(sendToPipeline(graph, text, fetchedUrl = "", vendors = emptyList()))
                    retry++
                }
            },
        )
    }
}

private sealed interface HomeLoad {
    data object Loading : HomeLoad
    /** Jobs per stage, and the jobs with a letter in progress (not in a quiet stage). */
    data class Loaded(val counts: Map<JobStage, Long>, val open: List<Opportunity>) : HomeLoad
    data class Failed(val message: String) : HomeLoad
}

@Composable
private fun StageRow(stage: JobStage, count: Long, onClick: () -> Unit) {
    val strong = count > 0 && !stage.quiet
    Row(
        Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .alpha(if (strong) 1f else 0.6f)
            .padding(vertical = 10.dp, horizontal = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(stage.title, Modifier.weight(1f), fontWeight = if (strong) FontWeight.SemiBold else FontWeight.Normal)
        Text("$count", fontWeight = if (strong) FontWeight.SemiBold else FontWeight.Normal)
    }
}

/** "Company — title" of the new letter in progress, or null when there is none. */
private fun liveLabel(s: WorkSession?): String? {
    if (s == null) return null
    val i = s.intake
    val parts = listOf(i.companyName, i.jobTitle).filter { it.isNotBlank() }
    return when {
        parts.isNotEmpty() -> parts.joinToString(" — ")
        i.jobText.isNotBlank() -> i.jobText.lineSequence().map { it.trim() }.firstOrNull { it.isNotEmpty() }?.take(60)
        else -> "the letter you were writing"
    }
}
