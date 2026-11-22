package org.videostreamer.app.stream

import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.media.Image
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.util.Log
import java.io.ByteArrayOutputStream

/**
 * A still picture for the iPad without touching the camera or the 4K recorder: the encoder's latest keyframe
 * (kept in memory) is decoded once, straight to a buffer (no ImageReader), and compressed to JPEG. Works with streaming off.
 *
 * Why no ImageReader: on the moto g stylus (2024) its Image.getPlanes() aborted the whole app with a native "JNI DETECTED ERROR:
 * non-zero capacity for nullptr pointer", which no try/catch can stop. Decoding to a buffer and asking the codec for its own
 * Image never goes through that path. A photo is optional, so after repeated failures we stop trying for a while instead of
 * ever risking the stream or the recording.
 */
class SnapshotMaker(private val width: () -> Int = { 1280 }, private val height: () -> Int = { 720 }, private val now: () -> Long = System::currentTimeMillis) {
    @Volatile private var lastKey: ByteArray? = null
    private var fails = 0
    private var pausedUntil = 0L

    /** Called for every encoded frame; only keyframes are kept (a reference swap, no copy). */
    fun offer(f: EncodedFrame) { if (f.isKeyframe) lastKey = f.data }

    fun jpeg(quality: Int = 55): ByteArray? {
        val key = lastKey ?: return null
        if (now() < pausedUntil) return null
        val out = try { decode(key, quality) } catch (e: Exception) { Log.w("VS", "snapshot failed: ${e.message}"); null }
        if (out != null) { fails = 0; return out }
        val until = backoff(++fails, now())
        if (until != null) { pausedUntil = until; fails = 0; Log.w("VS", "snapshots paused for 60 s after repeated failures") }
        return null
    }

    private fun decode(key: ByteArray, quality: Int): ByteArray? {
        val w = width(); val h = height()
        val codec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        try {
            val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, w, h)
                .apply { setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible) }
            codec.configure(format, null, null, 0)
            codec.start()
            val inIdx = codec.dequeueInputBuffer(500_000)
            if (inIdx < 0) return null
            codec.getInputBuffer(inIdx)!!.apply { clear(); put(key) }
            codec.queueInputBuffer(inIdx, 0, key.size, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)   // EOS flushes the single frame out
            val info = MediaCodec.BufferInfo()
            val deadline = now() + 2000
            while (now() < deadline) {
                val out = codec.dequeueOutputBuffer(info, 50_000)
                if (out < 0) continue                                 // try again later, or the output format changed
                try {
                    if (info.size > 0) {
                        val image = codec.getOutputImage(out) ?: return null
                        return image.use { toJpeg(it, quality) }
                    }
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return null
                } finally {
                    codec.releaseOutputBuffer(out, false)
                }
            }
            return null
        } finally {
            try { codec.stop() } catch (_: Exception) {}
            codec.release()
        }
    }

    /** Tile-sized JPEG: every `step`-th pixel (a 1080p frame becomes 960x540, so 8 phones at 1 photo/s stay light on Wi-Fi). */
    private fun toJpeg(img: Image, quality: Int): ByteArray {
        val s = step(img.width)
        val (w, h) = outSize(img.width, img.height)
        val nv21 = ByteArray(w * h * 3 / 2)
        val y = img.planes[0]; val u = img.planes[1]; val v = img.planes[2]
        var pos = 0
        for (row in 0 until h) { val base = row * s * y.rowStride; for (col in 0 until w) nv21[pos++] = y.buffer.get(base + col * s * y.pixelStride) }
        for (row in 0 until h / 2) for (col in 0 until w / 2) {
            nv21[pos++] = v.buffer.get(row * s * v.rowStride + col * s * v.pixelStride)
            nv21[pos++] = u.buffer.get(row * s * u.rowStride + col * s * u.pixelStride)
        }
        return ByteArrayOutputStream().also { YuvImage(nv21, ImageFormat.NV21, w, h, null).compressToJpeg(Rect(0, 0, w, h), quality, it) }.toByteArray()
    }

    companion object {
        const val TILE_MAX_W = 960
        const val PAUSE_MS = 60_000L
        const val FAILS_BEFORE_PAUSE = 2
        /** After `fails` failures in a row: the time to stay quiet until, or null while we may still try. */
        fun backoff(fails: Int, nowMs: Long): Long? = if (fails >= FAILS_BEFORE_PAUSE) nowMs + PAUSE_MS else null
        /** Integer downscale so the photo is at most TILE_MAX_W wide. */
        fun step(width: Int): Int = maxOf(1, (width + TILE_MAX_W - 1) / TILE_MAX_W)
        /** Output size for a decoded frame, both sides even (NV21 needs that). */
        fun outSize(width: Int, height: Int): Pair<Int, Int> { val s = step(width); return Pair(width / s / 2 * 2, height / s / 2 * 2) }
    }
}
