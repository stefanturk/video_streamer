package org.videostreamer.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.util.Log
import androidx.lifecycle.LifecycleService
import org.videostreamer.app.camera.Recorder4k
import org.videostreamer.app.camera.RecState
import org.videostreamer.app.camera.RigCamera

/** Foreground service that owns the camera and the recording. The Activity is only a UI. */
class RigService : LifecycleService() {
    private var camera: RigCamera? = null
    private var recorder: Recorder4k? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        when (intent?.action) {
            ACTION_START -> startRig()
            ACTION_STOP -> stopRig()
        }
        return START_NOT_STICKY
    }

    private fun startRig() {
        if (camera != null) return
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "video_streamer", NotificationManager.IMPORTANCE_LOW))
        val n = Notification.Builder(this, CHANNEL).setContentTitle("video_streamer recording")
            .setSmallIcon(android.R.drawable.ic_menu_camera).build()
        startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA)
        val cam = RigCamera(this, this)
        camera = cam
        recorder = Recorder4k(this, cam.videoCapture).also { rec ->
            cam.bind(null) { Log.e(TAG, it) }
            // start recording once the camera is bound (bind completes on the main thread executor)
            android.os.Handler(mainLooper).postDelayed({
                rec.start().onFailure { Log.e(TAG, "start failed: ${it.message}") }
                Log.i(TAG, "recording started")
            }, 1500)
        }
    }

    private fun stopRig() {
        recorder?.stop()
        // let Finalize run before tearing the camera down
        android.os.Handler(mainLooper).postDelayed({
            camera?.unbind(); camera = null; recorder = null
            stopForeground(STOP_FOREGROUND_REMOVE); stopSelf()
            Log.i(TAG, "stopped")
        }, 2000)
    }

    companion object {
        const val TAG = "VS"
        const val CHANNEL = "rig"
        const val ACTION_START = "org.videostreamer.app.START"
        const val ACTION_STOP = "org.videostreamer.app.STOP"
        fun intent(ctx: Context, action: String) = Intent(ctx, RigService::class.java).setAction(action)
    }
}
