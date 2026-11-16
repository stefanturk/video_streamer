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
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import android.widget.EditText
import org.videostreamer.app.stream.MonitorDecoder
import org.videostreamer.app.stream.SendState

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
    private lateinit var dest: EditText
    private lateinit var streamButton: Button
    private lateinit var liveBar: TextView
    private val zoomButtons = mutableMapOf<Float, Button>()
    private var currentZoom = 1f
    private var scope: kotlinx.coroutines.CoroutineScope? = null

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
        dest = EditText(this).apply {
            hint = "mac-ip:9000"; setSingleLine(); setTextColor(Color.WHITE); setHintTextColor(Color.GRAY); textSize = 16f
            setText(getSharedPreferences("vs", MODE_PRIVATE).getString("dest", ""))
        }
        streamButton = Button(this).apply { textSize = 20f; setOnClickListener { toggleStream() } }
        liveBar = TextView(this).apply { text = "LIVE"; textSize = 22f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setBackgroundColor(Color.RED); visibility = View.INVISIBLE }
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
            addView(liveBar, LinearLayout.LayoutParams(-1, -2)); addView(status); addView(zoomRow, LinearLayout.LayoutParams(-1, -2))
            addView(dest, LinearLayout.LayoutParams(-1, -2)); addView(streamButton, LinearLayout.LayoutParams(-1, -2)); addView(recButton, LinearLayout.LayoutParams(-1, 0, 1f))
        }
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; setBackgroundColor(Color.BLACK)
            addView(monitorView, LinearLayout.LayoutParams(0, -1, 1f).apply { gravity = Gravity.CENTER })
            addView(side, LinearLayout.LayoutParams(420, -1))
        })
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.CAMERA, Manifest.permission.POST_NOTIFICATIONS), 1)
        refresh()
    }

    override fun onStart() {
        super.onStart()
        // Camera + live view come on as soon as the app is open; Record only starts the 4K file.
        if (!RigHub.running.value) {
            startForegroundService(RigService.intent(this, RigService.ACTION_START).putExtra("dump", intent.getBooleanExtra("dump", false)))
            if (intent.getBooleanExtra("autostart", false) && !RigHub.recording.value) {
                startService(RigService.intent(this, RigService.ACTION_REC_START))   // queued until the camera is bound
                intent.removeExtra("autostart")
            }
            intent.getStringExtra("stream")?.let { d ->
                dest.setText(d); startService(RigService.intent(this, RigService.ACTION_STREAM_START).putExtra("dest", d))
                intent.removeExtra("stream")
            }
        }
        scope = kotlinx.coroutines.MainScope().also { sc ->
            sc.launch { RigHub.running.collect { refresh() } }
            sc.launch { RigHub.recording.collect { refresh() } }
            sc.launch { RigHub.sendState.collect { refresh() } }
        }
    }

    override fun onStop() {
        super.onStop()
        scope?.cancel(); scope = null
        // Leaving the app with nothing being recorded turns the camera off. A recording keeps the service alive.
        if (!RigHub.recording.value) stopService(RigService.intent(this, RigService.ACTION_STOP))
    }

    private fun toggle() {
        val action = if (RigHub.recording.value) RigService.ACTION_REC_STOP else RigService.ACTION_REC_START
        startService(RigService.intent(this, action))
    }

    private fun toggleStream() {
        if (RigHub.sendState.value != null) { startService(RigService.intent(this, RigService.ACTION_STREAM_STOP)); return }
        val d = dest.text.toString().trim()
        if (d.isEmpty()) { status.text = "type the Mac address first"; return }
        getSharedPreferences("vs", MODE_PRIVATE).edit().putString("dest", d).apply()
        startService(RigService.intent(this, RigService.ACTION_STREAM_START).putExtra("dest", d))
    }

    private fun setZoom(z: Float) {
        currentZoom = z
        RigHub.camera?.setZoom(z)
        Log.i("VS", "zoom $z range=${RigHub.camera?.zoomRange()}")
        refresh()
    }

    private fun refresh() {
        val rec = RigHub.recording.value
        val on = RigHub.running.value
        val send = RigHub.sendState.value
        recButton.text = if (rec) "Stop" else "Record"
        recButton.isEnabled = on
        streamButton.text = if (send != null) "Stop stream" else "Stream"
        streamButton.isEnabled = on
        liveBar.visibility = if (send is SendState.Connected) View.VISIBLE else View.INVISIBLE
        status.text = buildString {
            append(if (rec) "REC 4K" else if (on) "live view" else "starting camera...")
            when (send) {
                null -> {}
                is SendState.Connecting -> append(" | stream: connecting")
                is SendState.Connected -> append(" | streaming 720p")
                is SendState.Disconnected -> append(" | stream down, retrying")
            }
        }
        for ((z, b) in zoomButtons) b.alpha = if (z == currentZoom) 1f else 0.5f
    }
}
