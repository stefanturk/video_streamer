package org.videostreamer.app.stream

import android.media.MediaCodec
import android.media.MediaFormat
import android.util.Log
import android.view.Surface

/** Draws the encoded 720p stream on the screen so the shot can be framed. No extra camera surface needed. */
class MonitorDecoder(surface: Surface, width: Int = 1280, height: Int = 720) {
    private val codec: MediaCodec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
    @Volatile private var gotKey = false
    @Volatile private var released = false
    private val drain = Thread({
        val info = MediaCodec.BufferInfo()
        while (!released) {
            try {
                val idx = codec.dequeueOutputBuffer(info, 20_000)
                if (idx >= 0) codec.releaseOutputBuffer(idx, true)
            } catch (e: Exception) { if (!released) Log.w("VS", "monitor drain: ${e.message}"); break }
        }
    }, "monitor-drain")

    init {
        val fmt = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
            setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
        }
        codec.configure(fmt, surface, null, 0)
        codec.start()
        drain.start()
    }

    /** Called from the encoder thread. Starts at the first keyframe; drops frames if the decoder is busy. */
    fun feed(frame: EncodedFrame) {
        if (released) return
        if (!gotKey) { if (!frame.isKeyframe) return; gotKey = true }
        try {
            val idx = codec.dequeueInputBuffer(0)
            if (idx < 0) return
            val buf = codec.getInputBuffer(idx) ?: return
            buf.clear(); buf.put(frame.data)
            codec.queueInputBuffer(idx, 0, frame.data.size, frame.ptsUs, 0)
        } catch (e: Exception) { if (!released) Log.w("VS", "monitor feed: ${e.message}") }
    }

    fun release() {
        released = true
        drain.join(500)
        try { codec.stop() } catch (_: Exception) {}
        codec.release()
    }
}
