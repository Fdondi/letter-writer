package io.github.fdondi.letterwriter.data

import org.junit.Assert.assertEquals
import org.junit.Test

/** Same cases as the web app's errorReason test (OpportunitiesPage.test.jsx): real desktop errors. */
class ErrorReasonTest {
    @Test
    fun keepsTheReasonAndDropsTheExceptionClassAndDumps() {
        assertEquals(
            "Draft letter generation failed after 2 attempts",
            errorReason("RuntimeError: Draft letter generation failed after 2 attempts: [ThinkChunk(thinking=[TextChunk(text='The user wants')])]"),
        )
        assertEquals(
            "[WinError 206] The filename or extension is too long",
            errorReason("FileNotFoundError: [WinError 206] The filename or extension is too long"),
        )
        assertEquals(
            "Gemini generate_content failed: 404 NOT_FOUND.",
            errorReason("RuntimeError: Gemini generate_content failed: 404 NOT_FOUND. {'error': {'code': 404}}"),
        )
        assertEquals(
            "cursor-agent exited with 1: ⚠ Workspace Trust Required",
            errorReason("CursorError: cursor-agent exited with 1: ⚠ Workspace Trust Required\n\n  Cursor Agent can execute code"),
        )
        assertEquals("boom", errorReason("boom"))
    }
}
