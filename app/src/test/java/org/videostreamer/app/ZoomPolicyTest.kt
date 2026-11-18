package org.videostreamer.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ZoomPolicyTest {
    @Test fun presetsAreHalfOneTwoThree() {
        assertEquals(listOf(0.5f, 1f, 2f, 3f), ZoomPolicy.PRESETS)
    }

    @Test fun litPresetIsTheOneTheCameraIsActuallyAt() {
        assertEquals(2f, ZoomPolicy.litPreset(1.998f))
        assertEquals(1f, ZoomPolicy.litPreset(1f))
        assertEquals(null, ZoomPolicy.litPreset(1.4f))      // between steps (pinched): nothing lit
        assertEquals(null, ZoomPolicy.litPreset(null))
    }

    @Test fun clampKeepsRatioInsideCameraRange() {
        assertEquals(0.5f, ZoomPolicy.clamp(0.1f, 0.5f, 8f), 0.0001f)
        assertEquals(8f, ZoomPolicy.clamp(20f, 0.5f, 8f), 0.0001f)
        assertEquals(2f, ZoomPolicy.clamp(2f, 0.5f, 8f), 0.0001f)
    }

    @Test fun availablePresetsDropsHalfWhenCameraHasNoUltrawide() {
        assertEquals(listOf(1f, 2f, 3f), ZoomPolicy.availablePresets(1f, 8f))
        assertEquals(listOf(0.5f, 1f, 2f, 3f), ZoomPolicy.availablePresets(0.5f, 8f))
        assertEquals(listOf(1f, 2f), ZoomPolicy.availablePresets(1f, 2.5f))
    }

    @Test fun halfShownWhenUltrawideStopsJustShortOfHalf() {
        // the Pixel 7a and 8a report 0.53 as their widest: that IS the ultrawide, so 0.5x stays and goes to 0.53
        assertEquals(listOf(0.5f, 1f, 2f, 3f), ZoomPolicy.availablePresets(0.5305f, 8f))
        assertEquals(0.5305f, ZoomPolicy.clamp(0.5f, 0.5305f, 8f), 0.0001f)
    }

    @Test fun halfButtonIsOfferedOnAPhoneWhoseUltrawideStopsAt053() {
        assertTrue(ZoomPolicy.isOffered(0.5f, 0.5305f..8f))      // the strict "0.5 in range" test hid it on the 7a and 8a
        assertTrue(ZoomPolicy.isOffered(1f, 0.5305f..8f))
        assertFalse(ZoomPolicy.isOffered(0.5f, 1f..8f))          // no ultrawide: no button
        assertFalse(ZoomPolicy.isOffered(3f, 0.5f..2f))
        assertTrue(ZoomPolicy.isOffered(0.5f, null))             // camera not bound yet: show them all
    }
}
