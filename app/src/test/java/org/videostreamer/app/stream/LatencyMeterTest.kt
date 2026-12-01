package org.videostreamer.app.stream

import org.junit.Assert.*
import org.junit.Test

class LatencyMeterTest {
    @Test fun takesTheClockTheCameraStampsWith() {
        val m = LatencyMeter()
        // the camera stamps with nanoTime: that clock gives 0-5 s, the other (boot time incl. sleep) is hours off
        m.add(ptsUs = 1_000_000, monoUs = 1_150_000, realUs = 9_000_000_000, atMs = 0)
        assertEquals(150, m.medianMs(0))
        val r = LatencyMeter()
        r.add(ptsUs = 9_000_000_000, monoUs = 1_000_000, realUs = 9_000_200_000, atMs = 0)      // a phone stamping with boot time
        assertEquals(200, r.medianMs(0))
    }

    @Test fun neitherClockPlausibleMeansUnknownNotMadeUp() {
        val m = LatencyMeter()
        m.add(ptsUs = 50_000_000, monoUs = 1_000_000, realUs = 2_000_000, atMs = 0)            // the frame from the future
        m.add(ptsUs = 0, monoUs = 60_000_000, realUs = 70_000_000, atMs = 0)                   // a minute old: not a delay, a mix-up
        assertNull(m.medianMs(0))
    }

    @Test fun reportsTheMedianOfTheLastFewSeconds() {
        val m = LatencyMeter(windowMs = 3000)
        for ((i, d) in listOf(100, 300, 120, 110, 900).withIndex()) m.add(0, d * 1000L, 0, atMs = i * 100L)
        assertEquals(120, m.medianMs(500))
        assertNull(m.medianMs(500 + 3001))                                                     // stopped streaming: nothing current
    }
}
