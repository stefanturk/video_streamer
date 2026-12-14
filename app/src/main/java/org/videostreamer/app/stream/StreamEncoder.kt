package org.videostreamer.app.stream

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Bundle
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Log
import androidx.camera.core.Preview
import androidx.camera.core.SurfaceRequest
import java.util.concurrent.atomic.AtomicLong

/**
 * Independent 1080p (or 720p) H.264 encoder fed by the camera's Preview surface (the second encode; the 4K file is separate).
 * The codec is configured inside the surface request using the size CameraX actually gives us.
 */
class StreamEncoder(private val onFrame: (EncodedFrame) -> Unit) {
    private val thread = HandlerThread("stream-enc").also { it.start() }
    private val handler = Handler(thread.looper)
    @Volatile private var codec: MediaCodec? = null
    @Volatile private var csd: ByteArray? = null
    val framesOut = AtomicLong()
    val bytesOut = AtomicLong()
    @Volatile var configuredSize: String = "none"
    @Volatile var bitrateMode: String = "none"
    @Volatile private var renderer: CropRenderer? = null
    /** Camera capture to encoded frame, per frame (the phone's share of the picture delay). */
    val encMeter = LatencyMeter()
    /** "low-latency" when the encoder took LowLatency's settings, "default" when it refused them, "none" before it starts. */
    @Volatile var encMode: String = "none"

    @Volatile private var cropScale = 1f
    @Volatile private var cropUntilMs = 0L
    /** The stream is cropped (or easing back to wide) right now: positions found in it are not positions on the stage. */
    fun cropActive(): Boolean = cropScale > 1.01f || System.currentTimeMillis() < cropUntilMs

    /** Hold-to-zoom from the iPad: ease the stream (only) to `scale`x around (cx, cy) over rampMs. */
    fun crop(cx: Float, cy: Float, scale: Float, rampMs: Long) {
        cropScale = scale; cropUntilMs = System.currentTimeMillis() + rampMs + 500
        val r = renderer
        if (r == null) Log.w(TAG, "crop: no GL stage, stream stays wide") else r.crop(cx, cy, scale, rampMs)
    }

    val surfaceProvider = Preview.SurfaceProvider { request: SurfaceRequest ->
        val w = request.resolution.width
        val h = request.resolution.height
        var c = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        val bitrate = org.videostreamer.app.streamBitrate(w, h)
        val cbr = c.codecInfo.getCapabilitiesForType(MediaFormat.MIMETYPE_VIDEO_AVC).encoderCapabilities
            .isBitrateModeSupported(MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR)
        bitrateMode = if (cbr) "CBR" else "VBR"
        val fmt = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, w, h).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_FRAME_RATE, 30)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
            setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0)
            setInteger(MediaFormat.KEY_BITRATE_MODE,
                if (cbr) MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_CBR else MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR)
        }
        val callback = object : MediaCodec.Callback() {
            override fun onInputBufferAvailable(codec: MediaCodec, index: Int) {}
            override fun onOutputBufferAvailable(codec: MediaCodec, index: Int, info: MediaCodec.BufferInfo) {
                val buf = codec.getOutputBuffer(index)
                if (buf != null && info.size > 0) {
                    val bytes = ByteArray(info.size)
                    buf.position(info.offset); buf.limit(info.offset + info.size); buf.get(bytes)
                    if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
                        csd = bytes   // never queued as a frame; prepended to every keyframe below
                    } else {
                        val key = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
                        val head = csd
                        val data = if (key && head != null) head + bytes else bytes
                        encMeter.add(info.presentationTimeUs, System.nanoTime() / 1000, SystemClock.elapsedRealtimeNanos() / 1000, SystemClock.uptimeMillis())
                        framesOut.incrementAndGet(); bytesOut.addAndGet(data.size.toLong())
                        onFrame(EncodedFrame(data, info.presentationTimeUs, key))
                    }
                }
                codec.releaseOutputBuffer(index, false)
            }
            override fun onError(codec: MediaCodec, e: MediaCodec.CodecException) { Log.e(TAG, "encoder error: ${e.message}") }
            override fun onOutputFormatChanged(codec: MediaCodec, format: MediaFormat) {}
        }
        // Ask for each frame to come out as soon as it is encoded (2026-11-30: the moto held ~0.4 s inside the phone). An encoder that
        // refuses these settings gets the plain ones, on a fresh codec: the stream must never break because of this.
        val fast = MediaFormat(fmt).apply { for ((k, v) in LowLatency.extraKeys(c.name)) setInteger(k, v) }
        try {
            c.setCallback(callback, handler)
            c.configure(fast, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            encMode = "low-latency"
        } catch (e: Exception) {
            Log.w(TAG, "encoder refused the low-latency settings (${e.message}): plain settings")
            try { c.release() } catch (_: Exception) {}
            c = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
            c.setCallback(callback, handler)
            c.configure(fmt, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            encMode = "default"
        }
        val surface = c.createInputSurface()
        c.start()
        codec = c
        configuredSize = "${w}x$h $bitrateMode"
        // the camera draws into a GL stage that can crop (hold-to-zoom); without GL it feeds the encoder directly as before
        val gl = try { CropRenderer(surface, w, h).start() } catch (e: Throwable) { Log.w(TAG, "no crop stage: ${e.message}"); null }
        renderer = gl
        Log.i(TAG, "stream encoder started $configuredSize @ $bitrate bps, crop=${gl != null}, ${c.name} $encMode")
        // Release the codec only after CameraX is finished with the surface.
        request.provideSurface(gl?.input ?: surface, { handler.post(it) }) {
            if (renderer === gl) renderer = null
            gl?.release()
            try { c.stop() } catch (_: Exception) {}
            c.release(); surface.release()
            if (codec === c) codec = null
        }
    }

    fun requestKeyframe() {
        codec?.setParameters(Bundle().apply { putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0) })
    }

    fun shutdown() { thread.quitSafely() }

    companion object { const val TAG = "VS"; const val BITRATE = 3_000_000 }
}
