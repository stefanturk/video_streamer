package org.videostreamer.app.camera

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class StillMakerTest {
    @Test fun `a photo is taken at most once per interval`() {
        var t = 10_000L
        val th = StillThrottle(2000) { t }
        assertTrue(th.take())                    // the first frame is taken at once
        t += 100;  assertFalse(th.take())
        t += 1800; assertFalse(th.take())        // 1.9 s since the photo
        t += 100;  assertTrue(th.take())         // 2.0 s
        assertFalse(th.take())                   // and the clock restarts from that photo
    }

    @Test fun `a frame the camera hands over with row padding and interleaved chroma is packed as plain NV21`() {
        // 4x4 picture. Y rows are padded to 6 bytes; chroma planes are interleaved (pixel stride 2) with a row stride of 8.
        val y = ByteArray(6 * 4) { -1 }
        for (r in 0 until 4) for (c in 0 until 4) y[r * 6 + c] = (r * 4 + c).toByte()
        val u = ByteArray(8 * 2) { -1 }; val v = ByteArray(8 * 2) { -1 }
        for (r in 0 until 2) for (c in 0 until 2) { u[r * 8 + c * 2] = (100 + r * 2 + c).toByte(); v[r * 8 + c * 2] = (200 + r * 2 + c).toByte() }
        val out = packNv21(4, 4, y, 6, u, v, 8, 2)
        assertEquals(4 * 4 * 3 / 2, out.size)
        assertArrayEquals(ByteArray(16) { it.toByte() }, out.copyOfRange(0, 16))                       // Y with the padding gone
        // NV21 puts V first, then U, for each 2x2 block
        assertArrayEquals(byteArrayOf(200.toByte(), 100, 201.toByte(), 101, 202.toByte(), 102, 203.toByte(), 103), out.copyOfRange(16, 24))
    }
}
