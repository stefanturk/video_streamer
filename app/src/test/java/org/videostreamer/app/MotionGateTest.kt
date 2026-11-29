package org.videostreamer.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MotionGateTest {
    private fun still(g: MotionGate, from: Long, to: Long) { var t = from; while (t <= to) { g.feed(0f, 0f, 9.81f, t); t += 200 } }

    @Test fun startsAwakeSoTheScreenShowsWhenTheAppOpens() {
        val g = MotionGate(stillAfterMs = 10_000)
        assertFalse(g.isStill(0))
        g.feed(0f, 0f, 9.81f, 0)
        assertFalse(g.isStill(5_000))
    }

    @Test fun goesBlackAfterTheStillTime() {
        val g = MotionGate(stillAfterMs = 10_000)
        still(g, 0, 9_800)
        assertFalse(g.isStill(9_900))
        still(g, 10_000, 10_400)
        assertTrue(g.isStill(10_500))
    }

    @Test fun anyMovementWakesItAtOnce() {
        val g = MotionGate(stillAfterMs = 10_000)
        still(g, 0, 20_000)
        assertTrue(g.isStill(20_000))
        g.feed(3f, 0f, 9.81f, 20_200)                   // picked up
        assertFalse(g.isStill(20_200))
        still(g, 20_400, 30_000)
        assertFalse(g.isStill(30_000))                  // the clock restarted at the movement
        assertTrue(g.isStill(30_500))                  // (settling back down was movement too, at 20,400)
    }

    @Test fun sensorNoiseOnATripodIsNotMovement() {
        val g = MotionGate(stillAfterMs = 10_000)
        var t = 0L
        while (t <= 12_000) { g.feed(0.03f * ((t / 200) % 2), 0.02f, 9.81f, t); t += 200 }
        assertTrue(g.isStill(12_000))
    }

    @Test fun bassRumbleOnAStandIsNotMovement() {
        val g = MotionGate(stillAfterMs = 10_000)
        var t = 0L; var k = 0
        while (t <= 12_000) { val r = if (k++ % 2 == 0) 0.4f else -0.4f; g.feed(r, r * 0.5f, 9.81f + r, t); g.feedGyro(0.05f, 0.03f, 0.02f, t); t += 200 }
        assertTrue(g.isStill(12_000))
    }

    @Test fun turningThePhoneWakesItEvenWithoutAJolt() {
        val g = MotionGate(stillAfterMs = 10_000)
        still(g, 0, 20_000)
        g.feedGyro(0f, 0.8f, 0f, 20_200)                 // picked up and tilted slowly
        assertFalse(g.isStill(20_200))
    }

    @Test fun aTouchWakesIt() {
        val g = MotionGate(stillAfterMs = 10_000)
        still(g, 0, 20_000)
        g.poke(20_100)
        assertFalse(g.isStill(20_100))
        assertTrue(g.isStill(30_200))
    }

    @Test fun noBlackWhileSomethingNeedsAPerson() {
        assertEquals(0.01f, screenBrightnessFor(still = true, needsAttention = false), 0.0001f)
        assertEquals(-1f, screenBrightnessFor(still = true, needsAttention = true), 0.0001f)      // a warning or "plug me in" stays readable
        assertEquals(-1f, screenBrightnessFor(still = false, needsAttention = false), 0.0001f)
    }

    @org.junit.Test fun `upside down needs gravity clearly reversed and does not flicker`() {
        org.junit.Assert.assertFalse(upsideDown(false, 4.4f))      // right side up, pointing down (the 8a, measured)
        org.junit.Assert.assertFalse(upsideDown(false, -4f))       // not clearly reversed yet
        org.junit.Assert.assertTrue(upsideDown(false, -9.7f))      // upside down (the 8a, measured)
        org.junit.Assert.assertTrue(upsideDown(true, -4f))         // stays on until it is clearly back
        org.junit.Assert.assertFalse(upsideDown(true, 0f))
    }
}
