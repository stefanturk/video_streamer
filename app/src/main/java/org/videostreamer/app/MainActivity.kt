package org.videostreamer.app

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Bundle
import android.util.Log
import android.view.Gravity
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import org.videostreamer.app.stream.MonitorDecoder

/** 16:9 SurfaceView for the monitor. */
class AspectSurfaceView(context: Context) : SurfaceView(context) {
    override fun onMeasure(w: Int, h: Int) {
        val mw = View.MeasureSpec.getSize(w); val mh = View.MeasureSpec.getSize(h)
        val width = minOf(mw, mh * 16 / 9); val height = width * 9 / 16
        setMeasuredDimension(width, height)
    }
}

class MainActivity : Activity() {
    private lateinit var recButton: Button
    private lateinit var status: TextView
    private val zoomButtons = mutableMapOf<Float, Button>()
    private var currentZoom = 1f

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val monitorView = AspectSurfaceView(this)
        monitorView.holder.addCallback(object : SurfaceHolder.Callback {
            override fun surfaceCreated(h: SurfaceHolder) {
                RigHub.monitor = MonitorDecoder(h.surface)
                RigHub.encoder?.requestKeyframe()   // so the monitor can start immediately
            }
            override fun surfaceChanged(h: SurfaceHolder, f: Int, w: Int, hh: Int) {}
            override fun surfaceDestroyed(h: SurfaceHolder) { RigHub.monitor?.release(); RigHub.monitor = null }
        })
        status = TextView(this).apply { textSize = 15f; setTextColor(Color.WHITE); gravity = Gravity.CENTER }
        recButton = Button(this).apply { textSize = 28f; setOnClickListener { toggle() } }
        val zoomRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            for (z in ZoomPolicy.PRESETS) {
                val b = Button(this@MainActivity).apply { text = if (z == 1f) "1x" else "${z}x"; textSize = 16f; isAllCaps = false; setOnClickListener { setZoom(z) } }
                zoomButtons[z] = b; addView(b, LinearLayout.LayoutParams(0, -2, 1f))
            }
        }
        val side = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER; setPadding(8, 110, 8, 24)
            addView(status); addView(zoomRow, LinearLayout.LayoutParams(-1, -2)); addView(recButton, LinearLayout.LayoutParams(-1, 0, 1f))
        }
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; setBackgroundColor(Color.BLACK)
            addView(monitorView, LinearLayout.LayoutParams(0, -1, 1f).apply { gravity = Gravity.CENTER })
            addView(side, LinearLayout.LayoutParams(420, -1))
        })
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.CAMERA, Manifest.permission.POST_NOTIFICATIONS), 1)
        // Only auto-start on a fresh launch (not on Activity recreation) and only if the rig is not already running.
        if (savedInstanceState == null && intent.getBooleanExtra("autostart", false) && !RigHub.running.value) recButton.post { toggle() }
        refresh()
    }

    override fun onResume() { super.onResume(); refresh() }

    private fun toggle() {
        val start = !RigHub.running.value
        startForegroundService(RigService.intent(this, if (start) RigService.ACTION_START else RigService.ACTION_STOP)
            .putExtra("dump", intent.getBooleanExtra("dump", false)))
        if (start) RigHub.running.value = true else RigHub.running.value = false
        refresh()
    }

    private fun setZoom(z: Float) {
        currentZoom = z
        RigHub.camera?.setZoom(z)
        Log.i("VS", "zoom $z range=${RigHub.camera?.zoomRange()}")
        refresh()
    }

    private fun refresh() {
        val on = RigHub.running.value
        recButton.text = if (on) "Stop" else "Record"
        status.text = if (on) "REC 4K + stream 720p" else "ready"
        for ((z, b) in zoomButtons) b.alpha = if (z == currentZoom) 1f else 0.5f
    }
}
