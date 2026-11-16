package org.videostreamer.app

import org.junit.Assert.assertEquals
import org.junit.Test

class ZoomPolicyTest {
    @Test fun presetsAreHalfOneTwo() {
        assertEquals(listOf(0.5f, 1f, 2f), ZoomPolicy.PRESETS)
    }

    @Test fun clampKeepsRatioInsideCameraRange() {
        assertEquals(0.5f, ZoomPolicy.clamp(0.1f, 0.5f, 8f), 0.0001f)
        assertEquals(8f, ZoomPolicy.clamp(20f, 0.5f, 8f), 0.0001f)
        assertEquals(2f, ZoomPolicy.clamp(2f, 0.5f, 8f), 0.0001f)
    }

    @Test fun availablePresetsDropsHalfWhenCameraHasNoUltrawide() {
        assertEquals(listOf(1f, 2f), ZoomPolicy.availablePresets(1f, 8f))
        assertEquals(listOf(0.5f, 1f, 2f), ZoomPolicy.availablePresets(0.5f, 8f))
    }
}
