package org.videostreamer.app.stream

import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.media.Image
import android.media.ImageReader
import android.media.MediaCodec
import android.media.MediaFormat
import android.util.Log
import java.io.ByteArrayOutputStream

/**
 * A still picture for the iPad without touching the camera or the 4K recorder: the encoder's latest keyframe
 * (kept in memory) is decoded once into an ImageReader and compressed to JPEG. Works with streaming off.
 */
class SnapshotMaker(private val width: () -> Int = { 1280 }, private val height: () -> Int = { 720 }) {
    @Volatile private var lastKey: ByteArray? = null

    /** Called for every encoded frame; only keyframes are kept (a reference swap, no copy). */
    fun offer(f: EncodedFrame) { if (f.isKeyframe) lastKey = f.data }

    fun jpeg(quality: Int = 55): ByteArray? {
        val key = lastKey ?: return null
        val w = width(); val h = height()
        val reader = ImageReader.newInstance(w, h, ImageFormat.YUV_420_888, 2)
        val codec = MediaCodec.createDecoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        try {
            codec.configure(MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, w, h), reader.surface, null, 0)
            codec.start()
            val inIdx = codec.dequeueInputBuffer(500_000)
            if (inIdx < 0) return null
            codec.getInputBuffer(inIdx)!!.apply { clear(); put(key) }
            codec.queueInputBuffer(inIdx, 0, key.size, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)   // EOS flushes the single frame out
            val info = MediaCodec.BufferInfo()
            val deadline = System.currentTimeMillis() + 2000
            while (System.currentTimeMillis() < deadline) {
                val out = codec.dequeueOutputBuffer(info, 50_000)
                if (out >= 0) {
                    val hasFrame = info.size > 0
                    codec.releaseOutputBuffer(out, hasFrame)
                    if (hasFrame) break
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return null
                }
            }
            var image: Image? = null
            val until = System.currentTimeMillis() + 1000
            while (image == null && System.currentTimeMillis() < until) { image = reader.acquireLatestImage(); if (image == null) Thread.sleep(20) }
            return image?.use { toJpeg(it, quality) }
        } catch (e: Exception) {
            Log.w("VS", "snapshot failed: ${e.message}"); return null
        } finally {
            try { codec.stop() } catch (_: Exception) {}
            codec.release(); reader.close()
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
        /** Integer downscale so the photo is at most TILE_MAX_W wide. */
        fun step(width: Int): Int = maxOf(1, (width + TILE_MAX_W - 1) / TILE_MAX_W)
        /** Output size for a decoded frame, both sides even (NV21 needs that). */
        fun outSize(width: Int, height: Int): Pair<Int, Int> { val s = step(width); return Pair(width / s / 2 * 2, height / s / 2 * 2) }
    }
}
