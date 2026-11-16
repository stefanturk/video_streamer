package org.videostreamer.app

import org.junit.Assert.assertEquals
import org.junit.Test

class RecordingStoreTest {
    private fun f(name: String, pending: Boolean = false, size: Long = 1_000_000, durMs: Long = 60_000) = SavedFile(name, pending, size, durMs)

    @Test fun deletesOnlyFilesThatAreConfirmedSaved() {
        val files = listOf(f("VS_1.mp4"), f("VS_2.mp4", pending = true), f("VS_3.mp4", size = 0), f("VS_4.mp4", durMs = 0))
        assertEquals(listOf("VS_1.mp4"), RecordingStore.toPurge(files, current = null).map { it.name })
    }

    @Test fun neverTouchesTheFileBeingRecorded() {
        val files = listOf(f("VS_1.mp4"), f("VS_2.mp4"))
        assertEquals(listOf("VS_1.mp4"), RecordingStore.toPurge(files, current = "VS_2.mp4").map { it.name })
    }

    @Test fun onlyOurOwnRecordings() {
        assertEquals(emptyList<SavedFile>(), RecordingStore.toPurge(listOf(f("PXL_2026.mp4")), current = null))
    }
}
