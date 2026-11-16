package org.videostreamer.app.stream

/** One encoded H.264 access unit (Annex-B). Keyframes carry SPS/PPS in front. */
class EncodedFrame(val data: ByteArray, val ptsUs: Long, val isKeyframe: Boolean)

/**
 * Bounded hand-off between the encoder thread and the network thread. offer() never blocks. When full it drops the
 * oldest frame and then everything up to the next keyframe, because dropping one P-frame would corrupt the picture
 * until the next keyframe.
 */
class EncodedFrameQueue(private val maxFrames: Int = 30) {
    private val lock = Object()
    private val frames = ArrayDeque<EncodedFrame>()
    @Volatile var droppedCount: Int = 0
        private set

    val size: Int get() = synchronized(lock) { frames.size }

    fun offer(frame: EncodedFrame) = synchronized(lock) {
        if (frames.size >= maxFrames) {
            frames.removeFirst(); droppedCount++
            while (frames.isNotEmpty() && !frames.first().isKeyframe) { frames.removeFirst(); droppedCount++ }
        }
        frames.addLast(frame)
        lock.notifyAll()
    }

    /** Blocks until a frame is available. */
    fun take(): EncodedFrame = synchronized(lock) {
        while (frames.isEmpty()) lock.wait()
        frames.removeFirst()
    }

    fun clear() = synchronized(lock) { frames.clear() }
}
