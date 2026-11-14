package io.github.fdondi.letterwriter.data

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class JobPageFetcherTest {
    @Test
    fun linkedInIsNeverDownloaded() {
        assertFalse(JobPageFetcher.mayFetch("https://www.linkedin.com/jobs/view/123"))
        assertFalse(JobPageFetcher.mayFetch("https://ch.linkedin.com/jobs/view/123"))
        assertFalse(JobPageFetcher.mayFetch("https://lnkd.in/abc"))
        assertFalse(JobPageFetcher.mayFetch("not a url"))
    }

    @Test
    fun otherJobSitesAreDownloaded() {
        assertTrue(JobPageFetcher.mayFetch("https://www.jobs.ch/en/vacancies/detail/abc/"))
        assertTrue(JobPageFetcher.mayFetch("https://notlinkedin.com/jobs/1"))
    }
}
