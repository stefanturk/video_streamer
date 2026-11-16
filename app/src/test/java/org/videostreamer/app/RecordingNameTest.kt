package org.videostreamer.app

import java.util.TimeZone
import org.junit.Assert.assertEquals
import org.junit.Test

class RecordingNameTest {
    @Test fun fileNameUsesLocalTimeStamp() {
        // 2026-11-15 20:19:07 UTC
        val ms = 1794773947000L
        assertEquals("VS_20261115_201907.mp4", RecordingName.fileName(ms, TimeZone.getTimeZone("UTC")))
    }

    @Test fun fileNameHonoursTimeZone() {
        val ms = 1794773947000L
        assertEquals("VS_20261115_151907.mp4", RecordingName.fileName(ms, TimeZone.getTimeZone("America/New_York")))
    }
}
