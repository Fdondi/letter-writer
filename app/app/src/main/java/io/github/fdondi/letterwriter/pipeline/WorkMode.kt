package io.github.fdondi.letterwriter.pipeline

/** The app's two routes, each with its own letter in progress ([io.github.fdondi.letterwriter.AppGraph.mode]). */
enum class WorkMode {
    /** A new letter, written now from a pasted or shared posting. */
    LIVE,

    /** The desktop pipeline's jobs: triage them and finish the letters it drafted. */
    BATCH,
}
