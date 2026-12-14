package org.videostreamer.app.tracker

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.util.Log
import org.videostreamer.app.stream.EncodedFrame

/**
 * Runs the tracker on the phone's own live stream (2026-12-13): the encoded 720p/1080p frames are decoded by a second, hardware decoder and every
 * [every]th picture is shrunk to about [TARGET_W] pixels wide and handed to [TrackerCore]. Nothing is added to the camera, so the 4K file and the live
 * encoder are exactly as without it (an extra camera output beside the 4K file broke a phone once: see RigCamera.STILLS_BESIDE_4K). It only exists while
 * the control room asks for it (the angle's Follow switch is on and someone is tagged); otherwise this class is never created and costs nothing.
 *
 * Cost: one hardware decode of the stream (about what the on-screen monitor costs) plus ~0.3 M additions per look at [every] = 4 -> about 7 looks a second.
 * Expect the phone to run a little warmer and use more battery while it is on. [cropActive] pauses it while the iPad's hold-to-zoom has the stream
 * cropped, because positions are then of the cropped picture, not the whole stage.
 */
class TrackerRunner(private val width: Int, private val height: Int, private val every: Int = 4,
                    private val cropActive: () -> Boolean, private val send: (List<TrackFix>) -> Unit) {
    private val core = TrackerCore()
    private val codec: MediaCodec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
    @Volatile private var gotKey = false
    @Volatile private var released = false
    private var n = 0
    private val drain = Thread({
        val info = MediaCodec.BufferInfo()
        while (!released) {
            try {
                val idx = codec.dequeueOutputBuffer(info, 20_000)
                if (idx < 0) continue
                try {
                    if (info.size > 0 && ++n % every == 0 && core.active && !cropActive()) {
                        val img = codec.getOutputImage(idx)
                        if (img != null) img.use { im ->
                            val p = im.planes[0]
                            val g = shrink(p.buffer, im.width, im.height, p.rowStride)
                            val fixes = core.onFrame(g.first, g.second, g.third)
                            if (fixes.isNotEmpty()) send(fixes)
                        }
                    }
                } finally { codec.releaseOutputBuffer(idx, false) }
            } catch (e: Exception) { if (!released) Log.w("VS", "tracker: ${e.message}"); break }
        }
    }, "tracker-drain")

    init {
        val fmt = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible)
            setInteger(MediaFormat.KEY_LOW_LATENCY, 1)
        }
        codec.configure(fmt, null, null, 0)
        codec.start()
        drain.start()
    }

    fun setPeople(people: List<TrackInit>) = core.setPeople(people)

    /** Called from the encoder thread, like the monitor's feed: starts at a keyframe and drops frames when the decoder is busy. */
    fun feed(frame: EncodedFrame) {
        if (released) return
        if (!gotKey) { if (!frame.isKeyframe) return; gotKey = true }
        try {
            val idx = codec.dequeueInputBuffer(0)
            if (idx < 0) return
            val buf = codec.getInputBuffer(idx) ?: return
            buf.clear(); buf.put(frame.data)
            codec.queueInputBuffer(idx, 0, frame.data.size, frame.ptsUs, 0)
        } catch (e: Exception) { if (!released) Log.w("VS", "tracker feed: ${e.message}") }
    }

    fun release() {
        released = true
        drain.join(500)
        try { codec.stop() } catch (_: Exception) {}
        codec.release()
    }

    companion object {
        const val TARGET_W = 160
    }
}

/** The grey plane shrunk by whole steps to about [TrackerRunner.TARGET_W] wide: each small pixel is the mean of a 2x2 block at its corner. (grey, width, height) */
fun shrink(plane: java.nio.ByteBuffer, w: Int, h: Int, rowStride: Int): Triple<ByteArray, Int, Int> {
    val step = maxOf(1, w / TrackerRunner.TARGET_W)
    val sw = w / step; val sh = h / step
    val out = ByteArray(sw * sh)
    for (r in 0 until sh) for (c in 0 until sw) {
        val x = c * step; val y = r * step
        val x2 = minOf(x + 1, w - 1); val y2 = minOf(y + 1, h - 1)
        val s = (plane.get(y * rowStride + x).toInt() and 0xFF) + (plane.get(y * rowStride + x2).toInt() and 0xFF) +
                (plane.get(y2 * rowStride + x).toInt() and 0xFF) + (plane.get(y2 * rowStride + x2).toInt() and 0xFF)
        out[r * sw + c] = (s / 4).toByte()
    }
    return Triple(out, sw, sh)
}
