package org.videostreamer.app.stream

import org.junit.Assert.assertEquals
import org.junit.Test

class SnapshotSizeTest {
    @Test fun fullHdIsHalvedForTiles() = assertEquals(Pair(960, 540), SnapshotMaker.outSize(1920, 1080))
    @Test fun hdIsHalvedToo() = assertEquals(Pair(640, 360), SnapshotMaker.outSize(1280, 720))
    @Test fun smallFramesStayAsTheyAre() = assertEquals(Pair(960, 540), SnapshotMaker.outSize(960, 540))
    @Test fun fourKIsQuartered() = assertEquals(Pair(960, 540), SnapshotMaker.outSize(3840, 2160))
    @Test fun outputSidesAreEven() {
        val (w, h) = SnapshotMaker.outSize(1918, 1078)
        assertEquals(0, w % 2); assertEquals(0, h % 2)
    }
    @Test fun stepIsTheIntegerDownscale() = assertEquals(2, SnapshotMaker.step(1920))
    @Test fun oneFailureKeepsTryingButTwoPauseForAMinute() {
        assertEquals(null, SnapshotMaker.backoff(1, 1000L))
        assertEquals(61_000L, SnapshotMaker.backoff(2, 1000L))
    }
}
