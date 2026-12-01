package org.videostreamer.app.stream

import org.junit.Assert.*
import org.junit.Test

class LowLatencyTest {
    @Test fun everyEncoderIsAskedForLowLatencyAndRealTimePriority() {
        val k = LowLatency.extraKeys("c2.exynos.h264.encoder")
        assertEquals(1, k["latency"]); assertEquals(0, k["priority"])
        assertFalse(k.keys.any { it.startsWith("vendor.") })
    }

    @Test fun qualcommAlsoGetsItsOwnLowLatencySwitch() {
        for (n in listOf("c2.qti.avc.encoder", "OMX.qcom.video.encoder.avc"))
            assertEquals(1, LowLatency.extraKeys(n)["vendor.qti-ext-enc-low-latency.enable"])
    }

    @Test fun anUnknownEncoderGetsOnlyTheStandardKeys() {
        assertEquals(setOf("latency", "priority"), LowLatency.extraKeys("c2.android.avc.encoder").keys)
    }
}
