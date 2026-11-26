package org.videostreamer.app.camera

import android.graphics.BitmapFactory
import android.graphics.ImageFormat
import android.graphics.Matrix
import android.graphics.Rect
import android.graphics.YuvImage
import android.util.Log
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import java.io.ByteArrayOutputStream

/** At most one photo per `everyMs`: the first call is taken at once, then the clock restarts from each photo taken. */
class StillThrottle(private val everyMs: Long, private val now: () -> Long = System::currentTimeMillis) {
    private var last = Long.MIN_VALUE / 2
    fun take(): Boolean { val t = now(); if (t - last < everyMs) return false; last = t; return true }
}

/**
 * Tile photos for a phone that is kept out of the Stream (2026-11-25). Its live encoder is off, and the encoder's keyframes are
 * where the photos normally come from, so a very small camera output feeds this instead. Every frame is dropped except one per
 * interval (the camera is busy with the 4K file; this must cost it next to nothing).
 */
class StillMaker(everyMs: Long = 2000) : ImageAnalysis.Analyzer {
    private val throttle = StillThrottle(everyMs)
    @Volatile private var latest: ByteArray? = null

    /** The newest photo, or null before the first one. */
    fun jpeg(): ByteArray? = latest

    override fun analyze(image: ImageProxy) {
        try {
            if (!throttle.take()) return
            val w = image.width; val h = image.height
            val (yp, up, vp) = Triple(image.planes[0], image.planes[1], image.planes[2])
            val nv21 = packNv21(w, h, bytesOf(yp.buffer), yp.rowStride, bytesOf(up.buffer), bytesOf(vp.buffer), up.rowStride, up.pixelStride)
            val flat = ByteArrayOutputStream()
            YuvImage(nv21, ImageFormat.NV21, w, h, null).compressToJpeg(Rect(0, 0, w, h), 60, flat)
            latest = upright(flat.toByteArray(), image.imageInfo.rotationDegrees)
        } catch (e: Exception) {
            Log.w("VS", "still photo failed: ${e.message}")
        } finally {
            image.close()
        }
    }

    private fun bytesOf(b: java.nio.ByteBuffer): ByteArray { val a = ByteArray(b.remaining()); b.get(a); return a }

    private fun upright(jpeg: ByteArray, degrees: Int): ByteArray {
        if (degrees == 0) return jpeg
        val bmp = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) ?: return jpeg
        val turned = android.graphics.Bitmap.createBitmap(bmp, 0, 0, bmp.width, bmp.height, Matrix().apply { postRotate(degrees.toFloat()) }, true)
        val out = ByteArrayOutputStream()
        turned.compress(android.graphics.Bitmap.CompressFormat.JPEG, 60, out)
        return out.toByteArray()
    }
}

/**
 * A camera frame as plain NV21 (Y, then V and U interleaved): row padding dropped, and chroma read with whatever pixel stride the camera
 * uses (1 = planar, 2 = already interleaved). `uvRow` and `uvPixel` are the chroma planes' row and pixel strides.
 */
fun packNv21(w: Int, h: Int, y: ByteArray, yRow: Int, u: ByteArray, v: ByteArray, uvRow: Int, uvPixel: Int): ByteArray {
    val out = ByteArray(w * h * 3 / 2)
    for (r in 0 until h) System.arraycopy(y, r * yRow, out, r * w, w)
    var o = w * h
    for (r in 0 until h / 2) for (c in 0 until w / 2) {
        val i = r * uvRow + c * uvPixel
        out[o++] = v[i]; out[o++] = u[i]
    }
    return out
}
