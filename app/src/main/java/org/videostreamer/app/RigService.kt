package org.videostreamer.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Handler
import android.os.Looper
import android.util.Log
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import java.io.FileOutputStream
import org.videostreamer.app.camera.RecState
import org.videostreamer.app.camera.Recorder4k
import org.videostreamer.app.camera.RigCamera
import org.videostreamer.app.stream.EncodedFrameQueue
import org.videostreamer.app.stream.SrtSender
import org.videostreamer.app.stream.StreamEncoder

/**
 * Foreground service that owns the camera, the stream encoder and the recording. The Activity is only a UI.
 * ACTION_START turns the camera and stream encoder on (live view). ACTION_REC_START / ACTION_REC_STOP only
 * start and stop the 4K file: the camera is never rebound while recording.
 */
class RigService : LifecycleService() {
    private var camera: RigCamera? = null
    private var recorder: Recorder4k? = null
    private var encoder: StreamEncoder? = null
    private var dump: FileOutputStream? = null
    @Volatile private var streamQueue: EncodedFrameQueue? = null
    private var sender: SrtSender? = null
    private val main = Handler(Looper.getMainLooper())
    private var lastBytes = 0L
    @Volatile private var bound = false
    private var pendingRecord = false

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        when (intent?.action) {
            ACTION_START -> startRig(intent.getBooleanExtra("dump", false))
            ACTION_REC_START -> startRecording()
            ACTION_REC_STOP -> recorder?.stop()
            ACTION_STREAM_START -> startStream(intent.getStringExtra("dest") ?: "")
            ACTION_STREAM_STOP -> stopStream()
            ACTION_STOP -> stopSelf()
        }
        return START_NOT_STICKY
    }

    private fun startRig(dumpStream: Boolean) {
        if (camera != null) return
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "video_streamer", NotificationManager.IMPORTANCE_LOW))
        val n = Notification.Builder(this, CHANNEL).setContentTitle("video_streamer camera on")
            .setSmallIcon(android.R.drawable.ic_menu_camera).build()
        startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA)
        val enc = StreamEncoder { f -> dump?.write(f.data); RigHub.monitor?.feed(f); streamQueue?.offer(f) }
        encoder = enc; RigHub.encoder = enc
        if (dumpStream) dump = FileOutputStream(java.io.File(getExternalFilesDir(null), "stream_debug.h264"))
        val cam = RigCamera(this, this)
        camera = cam; RigHub.camera = cam
        val rec = Recorder4k(this, cam.videoCapture)
        recorder = rec
        lifecycleScope.launchWhenStarted {
            rec.state.collect { st ->
                RigHub.recording.value = st is RecState.Recording
                if (st is RecState.Failed) Log.e(TAG, "recording failed: ${st.message}")
            }
        }
        cam.bind(enc.surfaceProvider, { Log.e(TAG, it) }) {
            bound = true
            RigHub.running.value = true
            Log.i(TAG, "camera on")
            if (pendingRecord) { pendingRecord = false; startRecording() }
        }
        main.postDelayed(object : Runnable {
            override fun run() {
                val b = enc.bytesOut.get(); val kbps = (b - lastBytes) * 8 / 10 / 1000; lastBytes = b
                Log.i("VSStats", "enc=${enc.configuredSize} frames=${enc.framesOut.get()} stream_kbps=$kbps rec=${RigHub.recording.value} send=${RigHub.sendState.value?.javaClass?.simpleName} dropped=${streamQueue?.droppedCount}")
                main.postDelayed(this, 10_000)
            }
        }, 10_000)
    }

    private fun startStream(dest: String) {
        stopStream()
        val host = dest.substringBefore(":").trim()
        val port = dest.substringAfter(":", "9000").trim().toIntOrNull() ?: 9000
        if (host.isEmpty()) { Log.e(TAG, "no stream destination"); return }
        val q = EncodedFrameQueue(30)
        streamQueue = q
        sender = SrtSender(host, port, q, { RigHub.sendState.value = it }, { encoder?.requestKeyframe() }).also { it.start() }
        Log.i(TAG, "stream to $host:$port")
    }

    private fun stopStream() {
        sender?.stop(); sender = null; streamQueue = null
        RigHub.sendState.value = null
    }

    private fun startRecording() {
        if (!bound) { pendingRecord = true; return }
        recorder?.start()?.onFailure { Log.e(TAG, "start failed: ${it.message}") }
        Log.i(TAG, "recording started")
    }

    override fun onDestroy() {
        // Stop the file first so it finalizes, then release the camera.
        recorder?.stop()
        stopStream()
        main.removeCallbacksAndMessages(null)
        val cam = camera; val enc = encoder; val d = dump
        main.postDelayed({
            cam?.unbind(); d?.close(); enc?.shutdown()
        }, if (RigHub.recording.value) 2500 else 0)
        camera = null; recorder = null; encoder = null; dump = null; bound = false; pendingRecord = false
        RigHub.running.value = false; RigHub.recording.value = false; RigHub.camera = null; RigHub.encoder = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        Log.i(TAG, "stopped")
        super.onDestroy()
    }

    companion object {
        const val TAG = "VS"
        const val CHANNEL = "rig"
        const val ACTION_START = "org.videostreamer.app.START"
        const val ACTION_STOP = "org.videostreamer.app.STOP"
        const val ACTION_REC_START = "org.videostreamer.app.REC_START"
        const val ACTION_REC_STOP = "org.videostreamer.app.REC_STOP"
        const val ACTION_STREAM_START = "org.videostreamer.app.STREAM_START"
        const val ACTION_STREAM_STOP = "org.videostreamer.app.STREAM_STOP"
        fun intent(ctx: Context, action: String) = Intent(ctx, RigService::class.java).setAction(action)
    }
}
