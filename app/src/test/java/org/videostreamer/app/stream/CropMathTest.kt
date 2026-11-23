package org.videostreamer.app.stream

import org.junit.Assert.*
import org.junit.Test

class CropMathTest {
    private val eps = 1e-4f

    @Test fun scaleOneIsTheWholePicture() {
        val w = CropMath.window(0.9f, 0.1f, 1f)
        assertEquals(0f, w.left, eps); assertEquals(0f, w.top, eps); assertEquals(1f, w.size, eps)
    }

    @Test fun twoXIsAHalfSizeWindowCentredOnTheSpot() {
        val w = CropMath.window(0.5f, 0.5f, 2f)
        assertEquals(0.25f, w.left, eps); assertEquals(0.25f, w.top, eps); assertEquals(0.5f, w.size, eps)
    }

    @Test fun theWindowNeverLeavesThePictureSoThereAreNoBlackBars() {
        for (cx in listOf(0f, 0.05f, 0.5f, 0.97f, 1f)) for (cy in listOf(0f, 0.3f, 1f)) for (s in listOf(1f, 1.3f, 2f, 3f)) {
            val w = CropMath.window(cx, cy, s)
            assertTrue(w.left >= 0f && w.top >= 0f && w.left + w.size <= 1f + eps && w.top + w.size <= 1f + eps)
        }
        val corner = CropMath.window(1f, 1f, 2f)
        assertEquals(0.5f, corner.left, eps); assertEquals(0.5f, corner.top, eps)
    }

    @Test fun easesInOverTheRampAndStays() {
        val a = CropAnimator()
        a.set(0.5f, 0.5f, 2f, rampMs = 4000, nowMs = 0)
        assertEquals(1f, a.scaleAt(0), eps)
        val mid = a.scaleAt(2000)
        assertTrue("halfway is between 1x and 2x, got $mid", mid > 1.2f && mid < 1.8f)
        assertTrue(a.scaleAt(1000) < mid && mid < a.scaleAt(3000))
        assertEquals(2f, a.scaleAt(4000), eps)
        assertEquals(2f, a.scaleAt(60_000), eps)
        assertEquals(0.5f, a.windowAt(60_000).size, eps)
    }

    @Test fun theZoomIsMovingVisiblyAlmostAtOnceAndSettlesGently() {
        // the stream is already ~2 s behind, so a slow start read as "nothing, then a sudden rush": start moving at once, ease only at the end
        val a = CropAnimator()
        a.set(0.5f, 0.5f, 2f, rampMs = 4000, nowMs = 0)
        assertTrue("after half a second it should already be well on its way, got ${a.scaleAt(500)}", a.scaleAt(500) > 1.12f)
        val lastStep = a.scaleAt(4000) - a.scaleAt(3500)
        val firstStep = a.scaleAt(500) - a.scaleAt(0)
        assertTrue("it should settle gently: last half second moves less than the first ($lastStep vs $firstStep)", lastStep < firstStep / 3)
    }

    @Test fun easesOutFromWhereverItIs() {
        val a = CropAnimator()
        a.set(0.5f, 0.5f, 2f, rampMs = 4000, nowMs = 0)
        a.set(0.5f, 0.5f, 1f, rampMs = 4000, nowMs = 2000)     // let go halfway in
        val from = a.scaleAt(2000)
        assertTrue(from > 1.2f)
        assertTrue(a.scaleAt(4000) < from)
        assertEquals(1f, a.scaleAt(6000), eps)
    }

    @Test fun aSecondZoomHeadsStraightForTheNewSpotNotTheOldOne() {
        // zoomed on the top left, eased back out, then a zoom on the bottom right: the picture must never lean toward the old spot
        val a = CropAnimator()
        a.set(0.1f, 0.1f, 2f, rampMs = 1200, nowMs = 0)
        a.set(0.1f, 0.1f, 1f, rampMs = 1500, nowMs = 1200)
        a.set(0.9f, 0.9f, 2f, rampMs = 1200, nowMs = 10_000)
        for (t in listOf(0L, 50L, 100L, 200L, 400L, 600L, 900L, 1200L)) {
            val w = a.windowAt(10_000 + t)
            assertTrue("at +$t ms the picture leans to the old spot: $w", w.left + w.size / 2 >= 0.5f - eps && w.top + w.size / 2 >= 0.5f - eps)
        }
    }

    @Test fun rampZeroJumps() {
        val a = CropAnimator()
        a.set(0.2f, 0.2f, 2f, rampMs = 4000, nowMs = 0)
        a.set(0.2f, 0.2f, 1f, rampMs = 0, nowMs = 1000)
        assertEquals(1f, a.scaleAt(1000), eps)
    }

    @Test fun silly_values_are_clamped() {
        val a = CropAnimator()
        a.set(5f, -1f, 50f, rampMs = 0, nowMs = 0)
        val w = a.windowAt(0)
        assertEquals(1f / CropMath.MAX_SCALE, w.size, eps)
        assertTrue(w.left + w.size <= 1f + eps && w.top >= 0f)
    }
}
