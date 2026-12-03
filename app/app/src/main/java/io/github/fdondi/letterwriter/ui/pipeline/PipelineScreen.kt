package io.github.fdondi.letterwriter.ui.pipeline

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.fdondi.letterwriter.AppGraph
import io.github.fdondi.letterwriter.BuildConfig
import io.github.fdondi.letterwriter.data.Guidance
import io.github.fdondi.letterwriter.data.JobPageFetcher
import io.github.fdondi.letterwriter.data.Opportunity
import io.github.fdondi.letterwriter.data.OpportunityStatus
import io.github.fdondi.letterwriter.data.errorReason
import io.github.fdondi.letterwriter.pipeline.PipelineSession
import io.github.fdondi.letterwriter.pipeline.VendorFlowEngine
import io.github.fdondi.letterwriter.ui.common.BusyRow
import io.github.fdondi.letterwriter.ui.common.ErrorText
import io.github.fdondi.letterwriter.ui.common.SectionCard
import io.github.fdondi.letterwriter.ui.common.WarningList
import io.github.fdondi.letterwriter.ui.common.formatDollars
import io.github.fdondi.letterwriter.ui.intake.openInFirefox
import io.github.fdondi.letterwriter.ui.intake.sendToPipeline
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/** Stages over `opportunities.status`, in the order a job moves through them; [quiet] ones need nothing from the user. */
enum class JobStage(val title: String, val statuses: Set<OpportunityStatus>, val quiet: Boolean = false) {
    // APPROVED is the retired "needs text" wait: such jobs are reviewed again like proposals without text.
    REVIEW("To review", setOf(OpportunityStatus.PROPOSED, OpportunityStatus.APPROVED)),
    QUEUED("Queued", setOf(OpportunityStatus.CAPTURED)),
    RATED("Rated", setOf(OpportunityStatus.RATED)),
    RUNNING("Running", setOf(OpportunityStatus.DRAFTING)),
    // Ready while a letter is still out at a vendor's batch API; the desktop adds it when it comes.
    HALF_READY("Half ready", setOf(OpportunityStatus.READY)),
    READY("Ready", setOf(OpportunityStatus.READY)),
    FAILED("Failed", setOf(OpportunityStatus.FAILED)),
    ARCHIVE("Done", setOf(OpportunityStatus.DONE, OpportunityStatus.APPLIED, OpportunityStatus.SKIPPED, OpportunityStatus.ARCHIVED, OpportunityStatus.UNKNOWN), quiet = true),
    ;

    operator fun contains(job: Opportunity): Boolean = job.status in statuses && when (this) {
        HALF_READY -> job.vendorsPending.isNotEmpty()
        READY -> job.vendorsPending.isEmpty()
        else -> true
    }

    companion object {
        fun of(job: Opportunity): JobStage = entries.firstOrNull { job in it } ?: ARCHIVE
    }
}

sealed interface JobsLoad {
    data object Loading : JobsLoad
    data class Loaded(val jobs: List<Opportunity>) : JobsLoad
    data class Failed(val message: String) : JobsLoad
}

/** Jobs a stage shows at a time; "Show more" adds as many again. */
const val JOBS_PAGE = 10L

/**
 * The newest [limit] jobs with [stage]'s statuses, live from the store; [retry] re-subscribes after
 * a failure. Half ready and Ready share a status, so the caller still filters with `in stage`.
 */
@Composable
fun rememberJobs(graph: AppGraph, sub: String, stage: JobStage, limit: Long, retry: Int): JobsLoad {
    val jobsFlow: Flow<JobsLoad> = remember(sub, stage, limit, retry) {
        graph.opportunities.observe(sub, stage.statuses, limit)
            .map<List<Opportunity>, JobsLoad> { JobsLoad.Loaded(it) }
            .catch { e -> emit(JobsLoad.Failed("Could not load the job pipeline: ${VendorFlowEngine.describe(e)}")) }
    }
    val load by jobsFlow.collectAsState(initial = JobsLoad.Loading)
    return load
}

/** How many jobs each stage holds, from count queries (about one read per stage, not one per job). */
suspend fun stageCounts(graph: AppGraph, sub: String): Map<JobStage, Long> = coroutineScope {
    val store = graph.opportunities
    val halfReady = async { store.count(sub, JobStage.HALF_READY.statuses, pendingOnly = true) }
    val counts = JobStage.entries.filter { it != JobStage.HALF_READY }.associateWith { async { store.count(sub, it.statuses) } }
    val half = halfReady.await()
    counts.mapValues { (stage, n) -> if (stage == JobStage.READY) n.await() - half else n.await() } + (JobStage.HALF_READY to half)
}

// Same list as the web app: letter_writer_web/src/components/skipReasons.json, baked in by Gradle.
private val SKIP_REASONS = BuildConfig.SKIP_REASONS.toList()

// Skip reasons that ask for a detail, with the prompt shown for it; the detail rides along in the reason text ("Not my field — data science", "Location — Zug").
private val DETAIL_PROMPTS = mapOf(
    "Not my field" to "Which field does it lean towards? (optional)",
    "Location" to "Which location have we seen too much of? (optional)",
)

/** Statuses a job can be skipped from: not while the desktop drafts it. */
private val SKIPPABLE = setOf(
    OpportunityStatus.PROPOSED,
    OpportunityStatus.APPROVED,
    OpportunityStatus.CAPTURED,
    OpportunityStatus.RATED,
    OpportunityStatus.ARCHIVED,
    OpportunityStatus.FAILED,
    OpportunityStatus.READY,
)

/** Statuses a job can be approved without a letter from: anything not drafted yet. */
private val NO_LETTER_FROM = SKIPPABLE - OpportunityStatus.READY + OpportunityStatus.SKIPPED

/**
 * One [stage] of the desktop pipeline's jobs (OPPORTUNITY_PIPELINE_PLAN.md): triage proposals
 * (downloading the posting text of those without it, or capturing it in Firefox where that's not
 * possible), and open the drafts of ready ones. [onOpenJob] opens a
 * job's letter (its own, parked or new; `reload` takes the desktop's drafts again) and shows it.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun PipelineScreen(
    graph: AppGraph,
    stage: JobStage,
    onOpenJob: suspend (Opportunity, Boolean) -> Unit,
    modifier: Modifier = Modifier,
) {
    val user by graph.auth.user.collectAsState()
    val sub = user?.sub ?: return
    var retry by remember { mutableIntStateOf(0) }
    var limit by remember(stage) { mutableLongStateOf(JOBS_PAGE) }
    val load = rememberJobs(graph, sub, stage, limit, retry)
    val inProgress by graph.batchFlow.jobsInProgress.collectAsState(initial = emptySet())
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var busyId by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var adding by remember { mutableStateOf(false) }
    var skipping by remember { mutableStateOf<Opportunity?>(null) }
    var pasting by remember { mutableStateOf<Opportunity?>(null) }
    var guiding by remember { mutableStateOf<Opportunity?>(null) }
    var reloading by remember { mutableStateOf<Opportunity?>(null) }
    // Posting text downloaded for proposals that came without it, shown before approving; a failure says why.
    // shortcut: kept for this screen visit only, so reopening the stage downloads again; store it on the job if that gets slow.
    val downloaded = remember { mutableStateMapOf<String, Result<String>>() }
    val downloads = remember { Semaphore(2) }

    /** Runs [block] for job [id] with a busy row on its card; failures show above the list. */
    fun act(id: String, block: suspend () -> String?) {
        busyId = id
        error = null
        scope.launch {
            try {
                block()?.let { graph.flow.showMessage(it) }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = VendorFlowEngine.describe(e)
            } finally {
                busyId = null
            }
        }
    }

    fun open(job: Opportunity, reload: Boolean) = act(job.id) {
        onOpenJob(job, reload)
        null
    }

    Column(modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        if (stage == JobStage.REVIEW) {
            OutlinedButton(onClick = { adding = true }) { Text("Add a job") }
        }
        ErrorText(error)
        when (val l = load) {
            JobsLoad.Loading -> BusyRow("Loading the job pipeline")
            is JobsLoad.Failed -> {
                ErrorText(l.message)
                TextButton(onClick = { retry++ }) { Text("Try again") }
            }
            is JobsLoad.Loaded -> {
                val jobs = l.jobs.filter { it in stage }
                if (jobs.isEmpty()) Text(emptyText(stage), style = MaterialTheme.typography.bodyMedium)
                for (job in jobs) {
                    key(job.id) {
                        if (job.status in JobStage.REVIEW.statuses && job.captureText.isBlank() && job.url.isNotEmpty()) {
                            LaunchedEffect(job.id) {
                                if (job.id !in downloaded) {
                                    downloaded[job.id] = downloads.withPermit { runCatching { JobPageFetcher.fetch(job.url).text } }
                                        .onFailure { if (it is CancellationException) throw it }
                                }
                            }
                        }
                        val posting = downloaded[job.id]
                        JobCard(
                            job = job,
                            busy = busyId == job.id,
                            isCurrentLetter = job.id in inProgress,
                            downloaded = posting,
                            onApprove = { guidance ->
                                // Attaching the downloaded text is the approval: the job is queued with it.
                                val text = posting?.getOrNull()
                                act(job.id) {
                                    if (text != null) graph.opportunities.attachCapture(sub, job.id, text, via = "share_url", guidance = guidance).message
                                    else graph.opportunities.approve(sub, job.id, guidance).message
                                }
                            },
                            onGuide = { guiding = job },
                            onScore = { score ->
                                act(job.id) {
                                    graph.opportunities.rate(sub, job.id, score.toDouble())
                                    "Scored $score of 5: the desktop drafts the highest scored jobs first."
                                }
                            },
                            onSkip = { skipping = job },
                            onNoLetter = {
                                act(job.id) {
                                    graph.opportunities.transition(sub, job.id, NO_LETTER_FROM, OpportunityStatus.DONE, mapOf("no_letter" to true, "skip_reason" to null))
                                    "Approved without a letter: it is under Done."
                                }
                            },
                            onRestore = {
                                act(job.id) {
                                    graph.opportunities.transition(sub, job.id, setOf(OpportunityStatus.SKIPPED), OpportunityStatus.PROPOSED, mapOf("skip_reason" to null))
                                    "Back under To review."
                                }
                            },
                            onRetry = {
                                act(job.id) {
                                    graph.opportunities.transition(sub, job.id, setOf(OpportunityStatus.FAILED), OpportunityStatus.CAPTURED)
                                    "Queued again for the desktop's next run."
                                }
                            },
                            onPaste = { pasting = job },
                            onOpen = { open(job, reload = false) },
                            onReload = { reloading = job },
                            onOpenLink = {
                                runCatching { openInFirefox(context, job.url) }
                                    .onFailure { error = "Could not open the link: ${it.message}" }
                            },
                        )
                    }
                }
                // A full page means there may be more: older jobs load only when asked for.
                if (l.jobs.size.toLong() >= limit) {
                    OutlinedButton(onClick = { limit += JOBS_PAGE }) { Text("Show more") }
                }
            }
        }
    }

    if (adding) {
        TextDialog(
            title = "Add a job",
            hint = "Posting text or link",
            confirm = "Send to the desktop",
            onDismiss = { adding = false },
            onConfirm = { text ->
                adding = false
                act("add") { sendToPipeline(graph, text, fetchedUrl = "", vendors = emptyList()) }
            },
        )
    }
    pasting?.let { job ->
        TextDialog(
            title = "Posting text",
            hint = "Paste the full job posting",
            confirm = "Save",
            onDismiss = { pasting = null },
            onConfirm = { text ->
                pasting = null
                act(job.id) { graph.opportunities.attachCapture(sub, job.id, text, via = "share_text").message }
            },
        )
    }
    guiding?.let { job ->
        GuidanceDialog(
            onDismiss = { guiding = null },
            onApprove = { guidance ->
                guiding = null
                val text = downloaded[job.id]?.getOrNull()
                act(job.id) {
                    if (text != null) graph.opportunities.attachCapture(sub, job.id, text, via = "share_url", guidance = guidance).message
                    else graph.opportunities.approve(sub, job.id, guidance).message
                }
            },
        )
    }
    skipping?.let { job ->
        SkipDialog(
            onDismiss = { skipping = null },
            onSkip = { reason ->
                skipping = null
                act(job.id) {
                    graph.opportunities.transition(sub, job.id, SKIPPABLE, OpportunityStatus.SKIPPED, mapOf("skip_reason" to reason))
                    "Skipped."
                }
            },
        )
    }
    // Only the explicit reload asks: opening a job never replaces another job's letter or the new letter.
    reloading?.let { job ->
        AlertDialog(
            onDismissRequest = { reloading = null },
            title = { Text("Reload the drafts?") },
            text = { Text("Your answers and edits to this job on the phone are replaced by the drafts stored by the desktop.") },
            confirmButton = {
                TextButton(onClick = {
                    reloading = null
                    open(job, reload = true)
                }) { Text("Reload") }
            },
            dismissButton = { TextButton(onClick = { reloading = null }) { Text("Cancel") } },
        )
    }
}

private fun emptyText(stage: JobStage): String = when (stage) {
    JobStage.REVIEW -> "No proposals. The desktop proposes jobs from your job-alert mail."
    JobStage.QUEUED -> "Nothing waits for the desktop."
    JobStage.RATED -> "No rated jobs. The desktop rates new postings on its next run."
    JobStage.RUNNING -> "The desktop is not drafting anything right now."
    JobStage.HALF_READY -> "No job is waiting for a letter from a vendor's batch."
    JobStage.READY -> "No drafts are ready yet."
    JobStage.FAILED -> "Nothing failed."
    JobStage.ARCHIVE -> "No finished, skipped or archived jobs."
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun JobCard(
    job: Opportunity,
    busy: Boolean,
    isCurrentLetter: Boolean,
    downloaded: Result<String>?,
    onApprove: (Guidance) -> Unit,
    onGuide: () -> Unit,
    onScore: (Int) -> Unit,
    onSkip: () -> Unit,
    onNoLetter: () -> Unit,
    onRestore: () -> Unit,
    onRetry: () -> Unit,
    onPaste: () -> Unit,
    onOpen: () -> Unit,
    onReload: () -> Unit,
    onOpenLink: () -> Unit,
) {
    SectionCard(job.displayTitle) {
        val where = listOf(job.company, job.location, job.source.takeIf { it.isNotEmpty() && it != "manual" }.orEmpty())
            .filter { it.isNotBlank() }
        if (where.isNotEmpty()) Text(where.joinToString(" · "), style = MaterialTheme.typography.bodyMedium)
        Text(statusLine(job), style = MaterialTheme.typography.bodySmall)
        if (job.status == OpportunityStatus.PROPOSED && job.historyNote.isNotEmpty()) {
            Text(job.historyNote, style = MaterialTheme.typography.bodySmall)
        }
        if (job.status in setOf(OpportunityStatus.PROPOSED, OpportunityStatus.SKIPPED) && job.captureText.isNotBlank()) {
            Text("Posting text included: approving queues it for drafting.", style = MaterialTheme.typography.bodySmall)
        }
        val reviewing = job.status in JobStage.REVIEW.statuses
        val posting = job.captureText.ifBlank { downloaded?.getOrNull().orEmpty() }
        val downloadFailure = downloaded?.exceptionOrNull()?.takeIf { reviewing && posting.isBlank() }
        val viaFirefox = downloadFailure != null
        if (reviewing && posting.isNotBlank()) PostingPreview(posting)
        if (posting.isNotBlank() && job.status in SCORABLE) ScoreRow(job.fitScoreUser, enabled = !busy, onScore = onScore)
        if (reviewing && posting.isBlank() && job.url.isNotEmpty() && downloaded == null) BusyRow("Downloading the posting")
        downloadFailure?.let {
            Text(
                "Could not download the posting (${VendorFlowEngine.describe(it)}). " +
                    "Open it in Firefox and send it with the Letter Writer Capture extension: that approves it.",
                style = MaterialTheme.typography.bodySmall,
            )
        }
        if (job.outcomeLine.isNotEmpty()) {
            Text("Outcome: ${job.outcomeLine}", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
            job.feedbackQuotes.forEach { Text("“$it”", style = MaterialTheme.typography.bodySmall) }
        }
        if (busy) BusyRow("Working")

        when (job.status) {
            OpportunityStatus.READY, OpportunityStatus.DONE, OpportunityStatus.APPLIED -> ReadyDetails(job)
            OpportunityStatus.RATED -> job.fitScoreEffective?.let {
                Text("Fit: ${"★".repeat(it.toInt().coerceIn(1, 5))} ${String.format("%.1f", it)}", style = MaterialTheme.typography.bodyMedium)
            }
            OpportunityStatus.FAILED ->
                if (job.vendorsFailed.isEmpty()) WarningList(listOf("The desktop could not draft this job."))
                else VendorErrors(job.vendorsFailed)
            OpportunityStatus.SKIPPED -> if (job.skipReason.isNotEmpty()) Text("Reason: ${job.skipReason}", style = MaterialTheme.typography.bodySmall)
            OpportunityStatus.ARCHIVED -> if (job.skipReason.isNotEmpty()) Text("Reason: ${job.skipReason}", style = MaterialTheme.typography.bodySmall)
            else -> Unit
        }
        // Settled jobs keep their vendor errors (ready/done/applied show them with their drafts).
        if (job.status in setOf(OpportunityStatus.SKIPPED, OpportunityStatus.ARCHIVED) && job.vendorsFailed.isNotEmpty()) {
            VendorErrors(job.vendorsFailed)
        }
        if (job.vendorsRequested.isNotEmpty() && job.status in setOf(OpportunityStatus.CAPTURED, OpportunityStatus.DRAFTING)) {
            Text("Vendors: ${job.vendorsRequested.joinToString(", ") { PipelineSession.label(it) }}", style = MaterialTheme.typography.bodySmall)
        }

        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            val enabled = !busy
            if (viaFirefox) {
                Button(enabled = enabled, onClick = onOpenLink) { Text("Capture in Firefox") }
            } else if (job.url.isNotEmpty()) {
                TextButton(enabled = enabled, onClick = onOpenLink) { Text("Open posting") }
            }
            when (job.status) {
                OpportunityStatus.PROPOSED, OpportunityStatus.APPROVED -> {
                    // Without text there is nothing to approve yet: the download, Firefox or a paste supplies it.
                    if (posting.isNotBlank()) {
                        Button(enabled = enabled, onClick = { onApprove(Guidance()) }) { Text("Approve") }
                        OutlinedButton(enabled = enabled, onClick = onGuide) { Text("Incipit / outline") }
                    }
                    if (viaFirefox) OutlinedButton(enabled = enabled, onClick = onPaste) { Text("Paste text") }
                    TextButton(enabled = enabled, onClick = onSkip) { Text("Skip") }
                }
                OpportunityStatus.CAPTURED, OpportunityStatus.RATED -> {
                    TextButton(enabled = enabled, onClick = onPaste) { Text("Replace text") }
                    TextButton(enabled = enabled, onClick = onSkip) { Text("Skip") }
                }
                OpportunityStatus.FAILED -> {
                    Button(enabled = enabled, onClick = onRetry) { Text("Retry") }
                    TextButton(enabled = enabled, onClick = onSkip) { Text("Skip") }
                }
                OpportunityStatus.READY, OpportunityStatus.DONE, OpportunityStatus.APPLIED -> {
                    // Applications known only from mail have no drafts to open.
                    val hasDrafts = job.status == OpportunityStatus.READY || job.vendorsDone.isNotEmpty() || isCurrentLetter
                    if (hasDrafts) Button(enabled = enabled, onClick = onOpen) { Text(if (isCurrentLetter) "Continue the letter" else "Open the drafts") }
                    if (isCurrentLetter) TextButton(enabled = enabled, onClick = onReload) { Text("Reload from the desktop") }
                    if (job.status == OpportunityStatus.READY) TextButton(enabled = enabled, onClick = onSkip) { Text("Skip") }
                }
                OpportunityStatus.SKIPPED -> TextButton(enabled = enabled, onClick = onRestore) { Text("Restore") }
                // Archived jobs are re-enabled from the web app (the phone's rules don't allow it).
                OpportunityStatus.ARCHIVED -> TextButton(enabled = enabled, onClick = onSkip) { Text("Skip") }
                OpportunityStatus.DRAFTING, OpportunityStatus.UNKNOWN -> Unit
            }
            if (job.status in NO_LETTER_FROM) TextButton(enabled = enabled, onClick = onNoLetter) { Text("No letter needed") }
        }
    }
}

/** Jobs whose score still matters: the desktop has not picked them for drafting yet. */
private val SCORABLE = JobStage.REVIEW.statuses + setOf(OpportunityStatus.CAPTURED, OpportunityStatus.RATED)

/** The user's own 1–5 score for a job whose posting text they can read; it overrides the desktop's computed fit. */
@Composable
private fun ScoreRow(current: Double?, enabled: Boolean, onScore: (Int) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text("Your score", style = MaterialTheme.typography.bodyMedium)
        for (n in 1..5) {
            TextButton(
                enabled = enabled,
                onClick = { onScore(n) },
                modifier = Modifier.semantics { contentDescription = "Score $n of 5" },
            ) { Text(if (current != null && n <= current) "★" else "☆", style = MaterialTheme.typography.titleLarge) }
        }
    }
}

/** The posting text a proposal will be queued with, folded to a few lines. */
@Composable
private fun PostingPreview(text: String) {
    var expanded by remember { mutableStateOf(false) }
    Text(text, style = MaterialTheme.typography.bodySmall, maxLines = if (expanded) Int.MAX_VALUE else 6, overflow = TextOverflow.Ellipsis)
    TextButton(onClick = { expanded = !expanded }) { Text(if (expanded) "Show less" else "Show the whole posting") }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun ReadyDetails(job: Opportunity) {
    if (job.vendorsDone.isNotEmpty()) {
        Text("Drafts: ${job.vendorsDone.joinToString(", ") { PipelineSession.label(it) }}", style = MaterialTheme.typography.bodyMedium)
    }
    if (job.inputNeededCount > 0) {
        Text("${job.inputNeededCount} question(s) need your answer.", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
    }
    if (job.fitMatched.isNotEmpty()) Text("Matches: ${job.fitMatched.joinToString(", ")}", style = MaterialTheme.typography.bodySmall)
    if (job.fitGaps.isNotEmpty()) Text("Gaps: ${job.fitGaps.joinToString(", ")}", style = MaterialTheme.typography.bodySmall)
    val costs = listOfNotNull(
        job.costApiUsd?.let { "API ${formatDollars(it)}" },
        job.costSubscriptionUsd?.let { "subscription ≈ ${formatDollars(it)}" },
    )
    if (costs.isNotEmpty()) Text("Cost: ${costs.joinToString(", ")}", style = MaterialTheme.typography.bodySmall)
    if (job.vendorsFailed.isNotEmpty()) VendorErrors(job.vendorsFailed)
}

/** Each failed vendor with the reason in plain sight; "Details" opens the whole error when it says more. */
@Composable
private fun VendorErrors(failed: Map<String, String>) {
    var details by remember { mutableStateOf<Pair<String, String>?>(null) }
    SectionCard("Vendor errors") {
        failed.forEach { (vendor, error) ->
            val reason = errorReason(error)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "${PipelineSession.label(vendor)} failed: $reason",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                    modifier = Modifier.weight(1f),
                )
                if (reason != error.trim()) {
                    TextButton(onClick = { details = PipelineSession.label(vendor) to error.trim() }) { Text("Details") }
                }
            }
        }
    }
    details?.let { (vendor, error) ->
        AlertDialog(
            onDismissRequest = { details = null },
            title = { Text("$vendor failed") },
            text = { Text(error, style = MaterialTheme.typography.bodySmall, modifier = Modifier.verticalScroll(rememberScrollState())) },
            confirmButton = { TextButton(onClick = { details = null }) { Text("Close") } },
        )
    }
}

private fun statusLine(job: Opportunity): String {
    val what = when (job.status) {
        OpportunityStatus.PROPOSED -> "Proposed from a job alert"
        OpportunityStatus.APPROVED -> "Approved, waiting for the posting text"
        OpportunityStatus.CAPTURED -> "Waiting for the desktop's next run"
        OpportunityStatus.RATED -> "Rated by the desktop, waiting for a drafting slot"
        OpportunityStatus.DRAFTING -> listOf("Running on the desktop", job.progressLine).filter { it.isNotEmpty() }.joinToString(" · ")
        OpportunityStatus.READY ->
            if (job.vendorsPending.isEmpty()) "Drafts ready"
            else "Drafts ready · " + job.vendorsPending.joinToString { PipelineSession.label(it) } + " letter coming"
        OpportunityStatus.FAILED -> "Drafting failed"
        OpportunityStatus.DONE -> if (job.noLetter) "No letter needed" else "Letter saved"
        OpportunityStatus.APPLIED -> "Applied"
        OpportunityStatus.SKIPPED -> "Skipped"
        OpportunityStatus.ARCHIVED -> "Archived: not drafted within the archive window"
        OpportunityStatus.UNKNOWN -> "Status '${job.statusText}'"
    }
    if (job.status == OpportunityStatus.DRAFTING) {
        // The claim set updated_at; progress reports don't move it.
        val since = formatTime(job.runningSince.ifEmpty { job.updatedAt })
        return if (since.isEmpty()) what else "$what · since $since"
    }
    val at = formatTime(job.updatedAt.ifEmpty { job.createdAt })
    return if (at.isEmpty()) what else "$what · $at"
}

private val TIME_FORMAT: DateTimeFormatter = DateTimeFormatter.ofPattern("d MMM, HH:mm")

/** ISO time in the phone's zone; a timestamp without a zone (as Python may write) is shown as stored. */
private fun formatTime(iso: String): String {
    if (iso.isEmpty()) return ""
    return runCatching { TIME_FORMAT.format(Instant.parse(iso).atZone(ZoneId.systemDefault())) }
        .getOrElse { iso.take(16).replace('T', ' ') }
}

@Composable
internal fun TextDialog(title: String, hint: String, confirm: String, onDismiss: () -> Unit, onConfirm: (String) -> Unit) {
    var text by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            OutlinedTextField(value = text, onValueChange = { text = it }, label = { Text(hint) }, minLines = 4, maxLines = 10, modifier = Modifier.fillMaxWidth())
        },
        confirmButton = { TextButton(enabled = text.isNotBlank(), onClick = { onConfirm(text) }) { Text(confirm) } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

/** Approve with the opening and/or outline the desktop's drafts start from and follow. */
@Composable
private fun GuidanceDialog(onDismiss: () -> Unit, onApprove: (Guidance) -> Unit) {
    var incipit by remember { mutableStateOf("") }
    var outline by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Approve with guidance") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(value = incipit, onValueChange = { incipit = it }, label = { Text("Incipit: how the letter starts") }, minLines = 2, maxLines = 5, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(value = outline, onValueChange = { outline = it }, label = { Text("Outline: what each part says") }, minLines = 4, maxLines = 10, modifier = Modifier.fillMaxWidth())
            }
        },
        confirmButton = { TextButton(onClick = { onApprove(Guidance(incipit, outline)) }) { Text("Approve") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SkipDialog(onDismiss: () -> Unit, onSkip: (String) -> Unit) {
    var reason by remember { mutableStateOf("") }
    var fieldDetail by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Skip this job?") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    for (r in SKIP_REASONS) FilterChip(selected = reason == r, onClick = { reason = r }, label = { Text(r) })
                }
                DETAIL_PROMPTS[reason]?.let { prompt ->
                    OutlinedTextField(value = fieldDetail, onValueChange = { fieldDetail = it }, label = { Text(prompt) }, singleLine = true, modifier = Modifier.fillMaxWidth())
                }
                OutlinedTextField(value = reason, onValueChange = { reason = it }, label = { Text("Reason (optional)") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            }
        },
        confirmButton = {
            TextButton(onClick = {
                val r = reason.trim()
                val detail = fieldDetail.trim()
                onSkip(if (DETAIL_PROMPTS.containsKey(r) && detail.isNotEmpty()) "$r — $detail" else r)
            }) { Text("Skip") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
