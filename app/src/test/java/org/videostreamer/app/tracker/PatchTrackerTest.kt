package org.videostreamer.app.tracker

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Random

class PatchTrackerTest {
    private val w = 160; private val h = 90

    /** A grey stage with a textured "person" (bright head, striped body) whose left edge is at [left], plus a little noise. */
    private fun frame(left: Int, seed: Long = 1, person: Boolean = true): ByteArray {
        val f = ByteArray(w * h); val rnd = Random(seed)
        for (i in f.indices) f[i] = (60 + rnd.nextInt(6)).toByte()
        if (person) for (y in 20 until 80) for (x in left until left + 14) {
            if (x < 0 || x >= w) continue
            val v = if (y < 32) 230 else 90 + ((y / 3 + (x - left) / 2) % 2) * 100
            f[y * w + x] = v.toByte()
        }
        return f
    }

    @Test fun followsTheTappedPersonAcrossTheStage() {
        val t = PatchTracker(w, h)
        t.init(frame(40), 47f / w, 0.55f)
        var x = 0f; var conf = 0f
        for (left in 41..100 step 3) { val r = t.update(frame(left, left.toLong()))!!; x = r.first; conf = r.second }
        assertEquals((100 + 7) / w.toFloat(), x, 0.03f)
        assertTrue("confidence $conf", conf > 0.7f)
        assertFalse(t.lost)
    }

    @Test fun followsSomeoneWalkingBackToo() {
        val t = PatchTracker(w, h); t.init(frame(100), 107f / w, 0.55f)
        var x = 0f
        for (left in 99 downTo 20 step 4) x = t.update(frame(left, left.toLong()))!!.first
        assertEquals((20 + 7) / w.toFloat(), x, 0.04f)
    }

    @Test fun whenThePersonLeavesTheShotItHoldsItsPlaceAndSaysItIsNotSure() {
        val t = PatchTracker(w, h); t.init(frame(60), 67f / w, 0.55f)
        t.update(frame(62, 5))
        val before = t.x
        val r = t.update(frame(0, 6, person = false))!!
        assertTrue("conf ${r.second}", r.second < 0.5f)
        assertTrue(t.lost)
        assertEquals(before, r.first, 0.0001f)                                  // never jumps to a random spot
    }

    @Test fun aFlatPictureMatchesNothing() {
        val t = PatchTracker(w, h); t.init(frame(60), 67f / w, 0.55f)
        val r = t.update(ByteArray(w * h) { 70 })!!
        assertTrue(r.second < 0.5f); assertTrue(t.lost)
    }

    @Test fun findsThePersonAgainWhenTheyComeBackNearWhereTheyWere() {
        val t = PatchTracker(w, h); t.init(frame(60), 67f / w, 0.55f)
        t.update(frame(0, 6, person = false)); assertTrue(t.lost)
        val r = t.update(frame(64, 7))!!
        assertFalse(t.lost); assertEquals(71f / w, r.first, 0.03f)
    }

    @Test fun noWindowNoAnswer() { assertNull(PatchTracker(w, h).update(frame(40))) }

    @Test fun theCoreStartsAPersonOnlyWhenTheirTapPointMovedSoTheSameListAgainChangesNothing() {
        val core = TrackerCore()
        core.setPeople(listOf(TrackInit("p1", 47f / w, 0.55f)))
        val a = core.onFrame(frame(40), w, h)
        assertEquals(listOf("p1"), a.map { it.id }); assertEquals(1f, a[0].conf, 0f)          // first look: where it was tapped
        core.setPeople(listOf(TrackInit("p1", 47f / w, 0.55f)))                                  // the same list on the next reply
        val b = core.onFrame(frame(43, 2), w, h)
        assertEquals(50f / w, b[0].x, 0.03f)                                                       // it kept following, it did not restart
        core.setPeople(listOf(TrackInit("p1", 120f / w, 0.55f)))                                 // the tag was moved in the control room
        val c = core.onFrame(frame(113, 3), w, h)
        assertEquals(120f / w, c[0].x, 0.01f)
    }

    @Test fun theCoreFollowsTwoPeopleAndForgetsOneThatIsUntagged() {
        val core = TrackerCore()
        core.setPeople(listOf(TrackInit("p1", 47f / w, 0.55f), TrackInit("p2", 0.9f, 0.55f)))
        assertEquals(2, core.onFrame(frame(40), w, h).size)
        core.setPeople(listOf(TrackInit("p2", 0.9f, 0.55f)))
        assertEquals(listOf("p2"), core.onFrame(frame(40, 2), w, h).map { it.id })
        core.setPeople(emptyList())
        assertFalse(core.active); assertEquals(0, core.onFrame(frame(40, 3), w, h).size)
    }

    @Test fun aChangedPictureSizeStartsOver() {
        val core = TrackerCore(); core.setPeople(listOf(TrackInit("p1", 0.3f, 0.55f)))
        core.onFrame(frame(40), w, h)
        val big = ByteArray(320 * 180) { 80 }
        assertEquals(1f, core.onFrame(big, 320, 180)[0].conf, 0f)
    }
}
