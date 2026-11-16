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
import android.app.AlertDialog
import android.os.Handler
import android.os.Looper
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
    private lateinit var mainButton: Button
    private lateinit var status: TextView
    private lateinit var liveBar: TextView
    private val zoomButtons = mutableMapOf<Float, Button>()
    private var currentZoom = 1f
    private var scope: kotlinx.coroutines.CoroutineScope? = null
    private val handler = Handler(Looper.getMainLooper())
    private val dimRunnable = Runnable { dimScreen() }
    private val tick = object : Runnable { override fun run() { refresh(); handler.postDelayed(this, 1000) } }

    private fun prefs() = getSharedPreferences("vs", MODE_PRIVATE)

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
        status = TextView(this).apply {
            textSize = 15f; setTextColor(Color.WHITE); gravity = Gravity.CENTER
            setOnLongClickListener { editDestination(); true }   // the only setting: where to send the stream
        }
        liveBar = TextView(this).apply { text = "LIVE"; textSize = 22f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setBackgroundColor(Color.RED); visibility = View.INVISIBLE }
        mainButton = Button(this).apply { textSize = 28f; setOnClickListener { toggle() } }
        val zoomRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            for (z in ZoomPolicy.PRESETS) {
                val b = Button(this@MainActivity).apply { text = if (z == 1f) "1x" else "${z}x"; textSize = 16f; isAllCaps = false; setOnClickListener { setZoom(z) } }
                zoomButtons[z] = b; addView(b, LinearLayout.LayoutParams(0, -2, 1f))
            }
        }
        val side = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER; setPadding(8, 110, 8, 24)
            addView(liveBar, LinearLayout.LayoutParams(-1, -2)); addView(status, LinearLayout.LayoutParams(-1, -2))
            addView(zoomRow, LinearLayout.LayoutParams(-1, -2)); addView(mainButton, LinearLayout.LayoutParams(-1, 0, 1f))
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
        // Camera + live view come on as soon as the app is open; Start begins the 4K file and the stream.
        // Always ask for the camera: the service ignores it when already on. Trusting a stale `running` flag left the camera off after a lock/unlock.
        startForegroundService(RigService.intent(this, RigService.ACTION_START).putExtra("dump", intent.getBooleanExtra("dump", false)))
        run {
            prefs().edit().remove("dest").apply()     // 0.15 and older kept a hand-typed stream address; host.local decides now
            // adb shell am start -n org.videostreamer.app/.MainActivity --es server http://192.168.68.52:9200  (no typing on the phone)
            intent.getStringExtra("server")?.let { u -> prefs().edit().putString("server", u.trim()).apply(); intent.removeExtra("server") }
            if (intent.getBooleanExtra("autostart", false) && !RigHub.recording.value) { startSession(); intent.removeExtra("autostart") }
        }
        scope = kotlinx.coroutines.MainScope().also { sc ->
            sc.launch { RigHub.running.collect { refresh() } }
            sc.launch { RigHub.recording.collect { refresh(); scheduleDim() } }
            sc.launch { RigHub.sendState.collect { refresh() } }
            sc.launch { RigHub.notice.collect { refresh() } }
            sc.launch { RigHub.videoFlowing.collect { refresh() } }
        }
        handler.post(tick)
    }

    override fun onStop() {
        super.onStop()
        scope?.cancel(); scope = null
        handler.removeCallbacks(tick); handler.removeCallbacks(dimRunnable)
        // The rig keeps running when the app is left or the screen locks, so host.local can always reach the phone and Start Show
        // starts it (0.15 turned the camera off here, and a locked phone dropped off host.local). Swipe the app away to end it.
    }

    private fun startSession() {
        startService(RigService.intent(this, RigService.ACTION_REC_START))   // queued until the camera is bound; host.local starts the stream
    }

    private fun toggle() {
        // The phone's button is the recording only. Whether this phone streams is host.local's call (it is on air or about to be).
        if (RigHub.recording.value) startService(RigService.intent(this, RigService.ACTION_REC_STOP)) else startSession()
    }

    private fun editDestination() {
        val server = EditText(this).apply { hint = "http://host.local"; setSingleLine(); setText(prefs().getString("server", RigService.DEFAULT_SERVER)) }
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(40, 10, 40, 0); addView(TextView(context).apply { text = "host.local address" }); addView(server) }
        AlertDialog.Builder(this).setTitle("Settings").setView(box)
            .setPositiveButton("Save") { _, _ -> prefs().edit().putString("server", server.text.toString().trim().ifEmpty { RigService.DEFAULT_SERVER }).apply(); refresh() }
            .setNegativeButton("Cancel", null).show()
    }

    private fun setZoom(z: Float) {
        currentZoom = z; RigHub.zoom = z
        RigHub.camera?.setZoom(z)
        Log.i("VS", "zoom $z range=${RigHub.camera?.zoomRange()}")
        refresh()
    }

    // Power saving: 3 minutes into a recording the screen drops to minimum brightness and stops being held awake; a touch restores it.
    private fun scheduleDim() {
        handler.removeCallbacks(dimRunnable)
        if (RigHub.recording.value) handler.postDelayed(dimRunnable, 180_000) else wakeScreen()
    }

    private fun dimScreen() {
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.attributes = window.attributes.also { it.screenBrightness = 0.01f }
    }

    private fun wakeScreen() {
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.attributes = window.attributes.also { it.screenBrightness = WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE }
    }

    override fun onUserInteraction() {
        super.onUserInteraction()
        wakeScreen(); scheduleDim()
    }

    private fun refresh() {
        val rec = RigHub.recording.value
        val on = RigHub.running.value
        val send = RigHub.sendState.value
        val camOk = checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        val notice = RigPolicy.missingPermissionNotice(camOk, true) ?: RigHub.notice.value
        mainButton.text = if (rec || send != null) "Stop" else "Start"
        mainButton.isEnabled = on
        val flowing = RigHub.videoFlowing.value
        liveBar.visibility = if (isLive(send, flowing)) View.VISIBLE else View.INVISIBLE
        val secs = if (rec && RigHub.recSince > 0) (System.currentTimeMillis() - RigHub.recSince) / 1000 else 0L
        status.text = if (!on && notice == null) "starting camera..." else statusLine(rec, secs, send, notice, flowing) +
            (if (!rec) "\nhold here for settings" else "")
        for ((z, b) in zoomButtons) b.alpha = if (z == currentZoom) 1f else 0.5f
    }
}
