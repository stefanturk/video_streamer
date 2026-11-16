package org.videostreamer.app.stream

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class EncodedFrameQueueTest {
    private fun frame(i: Int, key: Boolean) = EncodedFrame(byteArrayOf(i.toByte()), i * 33_333L, key)

    @Test fun fullQueueDropsToNextKeyframe() {
        val q = EncodedFrameQueue(maxFrames = 30)
        for (i in 0 until 30) q.offer(frame(i, key = i % 10 == 0))   // keyframes at 0, 10, 20
        q.offer(frame(30, key = false))                              // overflow
        assertTrue("some frames dropped", q.droppedCount > 0)
        assertTrue("queue now starts at a keyframe", q.take().isKeyframe)
    }

    @Test fun offerNeverBlocks() {
        val q = EncodedFrameQueue(maxFrames = 30)
        val t0 = System.nanoTime()
        for (i in 0 until 1000) q.offer(frame(i, key = i % 30 == 0))
        val ms = (System.nanoTime() - t0) / 1_000_000
        assertTrue("1000 offers took ${ms} ms", ms < 1000)
    }

    @Test fun clearEmptiesQueue() {
        val q = EncodedFrameQueue(maxFrames = 30)
        q.offer(frame(0, key = true)); q.offer(frame(1, key = false))
        q.clear()
        assertEquals(0, q.size)
    }
}
