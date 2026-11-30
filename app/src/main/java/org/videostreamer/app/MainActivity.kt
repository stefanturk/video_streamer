package org.videostreamer.app

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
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
import org.videostreamer.app.hub.ControlRoomView
import org.videostreamer.app.hub.HubHolder
import org.videostreamer.app.hub.HubService
import org.videostreamer.app.hub.Role
import org.videostreamer.app.hub.SETUP_HELP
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
    private lateinit var status: TextView
    private lateinit var liveBar: TextView
    private lateinit var featureBtn: Button
    private lateinit var featuredBox: TextView
    private lateinit var warnCard: TextView
    private lateinit var nudgeCard: TextView
    private lateinit var root: LinearLayout
    private lateinit var blackout: View
    private lateinit var tally: View
    private lateinit var flipCard: TextView
    private lateinit var controlBtn: Button
    private lateinit var controlView: ControlRoomView
    /** The control-room screen is up (instead of the camera view). */
    private var controlShown = false
    private val gate = MotionGate()
    private val zoomButtons = mutableMapOf<Float, Button>()
    private var scope: kotlinx.coroutines.CoroutineScope? = null
    private val handler = Handler(Looper.getMainLooper())
    private val tick = object : Runnable { override fun run() { refresh(); if (controlShown) controlView.refresh(); handler.postDelayed(this, 1000) } }

    private fun rounded(color: Int, radius: Float = 28f) = GradientDrawable().apply { setColor(color); cornerRadius = radius }

    private fun prefs() = getSharedPreferences("vs", MODE_PRIVATE)

    /** The phone's Wi-Fi right now; null if the OS will not say. The name is only there if the OS allows it (it needs the location permission, which we do not ask for). */
    @Suppress("DEPRECATION")
    private fun wifiNow(): WifiNow? = try {
        val wm = applicationContext.getSystemService(android.net.wifi.WifiManager::class.java)
        val ip = wm?.dhcpInfo?.ipAddress ?: 0
        if (wm == null) null else WifiNow(wm.isWifiEnabled && ip != 0, wm.dhcpInfo?.gateway ?: 0, cleanSsid(wm.connectionInfo?.ssid))
    } catch (e: Exception) { null }

    /** The Wi-Fi where the control room last answered: kept so a later "can't reach it" can say whether this is the wrong network. */
    private fun goodWifi(): WifiGood? = prefs().takeIf { it.contains("good_gw") }?.let { WifiGood(it.getInt("good_gw", 0), it.getString("good_ssid", null)) }

    private fun rememberGoodWifi(w: WifiNow) {
        if (w.gateway == 0) return
        val p = prefs()
        if (p.getInt("good_gw", 0) == w.gateway && (w.ssid == null || p.getString("good_ssid", null) == w.ssid)) return
        p.edit().putInt("good_gw", w.gateway).putString("good_ssid", w.ssid ?: p.getString("good_ssid", null).takeIf { p.getInt("good_gw", 0) == w.gateway }).apply()
    }
    private fun role() = Role.parse(prefs().getString(Role.PREF, null))

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // The screen is not held on: it times out like any app's to save power. The rig lives in RigService and keeps going.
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
            textSize = 20f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setPadding(16, 18, 16, 18)
            setOnLongClickListener { editDestination(); true }   // the only setting: where to send the stream
        }
        // Red card, only when host.local cannot be reached: the one thing that needs a person to act
        warnCard = TextView(this).apply {
            textSize = 20f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setPadding(16, 22, 16, 22)
            setTypeface(typeface, android.graphics.Typeface.BOLD); background = rounded(Color.rgb(190, 20, 30)); visibility = View.GONE
        }
        // Amber card: running down and not charging
        nudgeCard = TextView(this).apply {
            textSize = 20f; setTextColor(Color.BLACK); gravity = Gravity.CENTER; setPadding(16, 18, 16, 18)
            setTypeface(typeface, android.graphics.Typeface.BOLD); background = rounded(Color.rgb(255, 190, 40)); visibility = View.GONE
        }
        // Green box: this camera is on the TVs right now, whoever put it there. Sits above LIVE.
        featuredBox = TextView(this).apply {
            text = "FEATURED"; textSize = 24f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setPadding(0, 16, 0, 16)
            setTypeface(typeface, android.graphics.Typeface.BOLD); background = rounded(Color.rgb(30, 160, 70)); visibility = View.GONE
        }
        liveBar = TextView(this).apply {
            text = "LIVE"; textSize = 20f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setPadding(0, 10, 0, 10)
            setTypeface(typeface, android.graphics.Typeface.BOLD); background = rounded(Color.RED); visibility = View.INVISIBLE
        }
        val zoomRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; background = rounded(Color.rgb(34, 34, 34), 40f); setPadding(6, 6, 6, 6)
            for (z in ZoomPolicy.PRESETS) {
                val b = Button(this@MainActivity).apply {
                    text = if (z == 1f) "1x" else "${z}x"; textSize = 16f; isAllCaps = false; stateListAnimator = null
                    minWidth = 0; minHeight = 0; setPadding(0, 18, 0, 18); setOnClickListener { setZoom(z) }
                }
                zoomButtons[z] = b; addView(b, LinearLayout.LayoutParams(0, -2, 1f).apply { setMargins(3, 0, 3, 0) })
            }
        }
        // Feature me: someone walking around with this phone puts it on air until they press again (or the iPad picks another)
        featureBtn = Button(this).apply {
            textSize = 20f; isAllCaps = false; stateListAnimator = null; setPadding(0, 34, 0, 34)
            setOnClickListener { RigHub.uplink?.pressFeature(); refresh() }
        }
        // The control room: this phone runs the show for the others (and may film too). Long-press: choose what this phone does.
        controlBtn = Button(this).apply {
            text = "Control room"; textSize = 18f; isAllCaps = false; stateListAnimator = null; setPadding(0, 24, 0, 24)
            background = rounded(Color.rgb(45, 45, 60)); setTextColor(Color.WHITE)
            setOnClickListener { if (role().hosts) showControl(true) else chooseRole() }
            setOnLongClickListener { chooseRole(); true }
        }
        val side = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER; setPadding(14, 60, 14, 24)
            background = rounded(Color.rgb(18, 18, 18), 0f)
            addView(warnCard, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = 14 })
            addView(nudgeCard, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = 14 })
            addView(featuredBox, LinearLayout.LayoutParams(-1, -2).apply { bottomMargin = 10 })
            addView(liveBar, LinearLayout.LayoutParams(-1, -2))
            addView(status, LinearLayout.LayoutParams(-1, -2).apply { topMargin = 10; bottomMargin = 10 })
            addView(zoomRow, LinearLayout.LayoutParams(-1, -2))
            addView(featureBtn, LinearLayout.LayoutParams(-1, -2).apply { topMargin = 24 })
            addView(controlBtn, LinearLayout.LayoutParams(-1, -2).apply { topMargin = 24 })
        }
        root = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; setBackgroundColor(Color.BLACK)
            addView(monitorView, LinearLayout.LayoutParams(0, -1, 1f).apply { gravity = Gravity.CENTER })
            addView(side, LinearLayout.LayoutParams(420, -1))
        }
        // Black when the phone has sat still for a while (on a stand), back the moment it moves or is touched. Always on, no button.
        blackout = View(this).apply { setBackgroundColor(Color.BLACK); visibility = View.GONE; isClickable = true }
        tally = View(this).apply {
            background = GradientDrawable().apply { setColor(Color.TRANSPARENT); setStroke(14, Color.rgb(220, 30, 40)) }
            visibility = View.GONE; isClickable = false; isFocusable = false
        }
        // Upside-down card: over the whole picture and drawn turned 180 degrees, so the person holding the phone upside down can read it
        flipCard = TextView(this).apply {
            text = "UPSIDE DOWN\nThis phone's picture is upside down.\nTurn it the other way up"
            textSize = 34f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setPadding(40, 40, 40, 40)
            setTypeface(typeface, android.graphics.Typeface.BOLD); setBackgroundColor(Color.argb(215, 190, 20, 30))
            rotation = 180f; visibility = View.GONE; isClickable = false; isFocusable = false
        }
        controlView = ControlRoomView(this, HubHolder.get(this), object : ControlRoomView.Actions {
            override val canFilm get() = role().films
            override fun backToCamera() = showControl(false)
            override fun chooseRole() = this@MainActivity.chooseRole()
            override fun showHelp() = this@MainActivity.showHelp()
        }).apply { visibility = View.GONE }
        setContentView(android.widget.FrameLayout(this).apply {
            addView(root, -1, -1); addView(controlView, -1, -1); addView(tally, -1, -1); addView(flipCard, -1, -1); addView(blackout, -1, -1)
        })
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED ||
            checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.CAMERA, Manifest.permission.RECORD_AUDIO, Manifest.permission.POST_NOTIFICATIONS), 1)
        askToStayAwake()
        refresh()
    }

    /** The phones sit still on stands, so Doze would cut their network with the screen off. Ask once to be left alone. */
    private fun askToStayAwake() {
        val pm = getSystemService(android.os.PowerManager::class.java)
        if (pm.isIgnoringBatteryOptimizations(packageName)) return
        try {
            startActivity(android.content.Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, android.net.Uri.parse("package:$packageName")))
        } catch (e: Exception) { Log.w("VS", "battery exemption: ${e.message}") }
    }

    override fun onStart() {
        super.onStart()
        // Camera + live view come on as soon as the app is open; Start begins the 4K file and the stream.
        // Always ask for the camera: the service ignores it when already on. Trusting a stale `running` flag left the camera off after a lock/unlock.
        applyRole()
        run {
            prefs().edit().remove("dest").apply()     // 0.15 and older kept a hand-typed stream address; host.local decides now
            // adb shell am start -n org.videostreamer.app/.MainActivity --es server http://192.168.68.52:9200  (no typing on the phone)
            intent.getStringExtra("server")?.let { u -> prefs().edit().putString("server", u.trim()).apply(); intent.removeExtra("server") }
        }
        scope = kotlinx.coroutines.MainScope().also { sc ->
            sc.launch { RigHub.running.collect { refresh() } }
            sc.launch { RigHub.recording.collect { refresh() } }
            sc.launch { RigHub.sendState.collect { refresh() } }
            sc.launch { RigHub.notice.collect { refresh() } }
            sc.launch { RigHub.videoFlowing.collect { refresh() } }
            sc.launch { RigHub.featured.collect { refresh() } }
            sc.launch { RigHub.onAir.collect { refresh() } }
            sc.launch { RigHub.showOn.collect { refresh() } }
            sc.launch { RigHub.liveOn.collect { refresh() } }
        }
        gate.poke(System.currentTimeMillis())
        getSystemService(android.hardware.SensorManager::class.java).let { sm ->
            sm.getDefaultSensor(android.hardware.Sensor.TYPE_ACCELEROMETER)?.let { sm.registerListener(motion, it, android.hardware.SensorManager.SENSOR_DELAY_NORMAL) }
            sm.getDefaultSensor(android.hardware.Sensor.TYPE_GYROSCOPE)?.let { sm.registerListener(motion, it, android.hardware.SensorManager.SENSOR_DELAY_NORMAL) }
        }
        handler.post(tick)
    }

    /** Movement wakes the screen at once; going black is left to the 1 s tick. */
    @Volatile private var upsideDownNow = false
    private val motion = object : android.hardware.SensorEventListener {
        override fun onSensorChanged(e: android.hardware.SensorEvent) {
            val was = gate.isStill(System.currentTimeMillis())
            if (e.sensor.type == android.hardware.Sensor.TYPE_GYROSCOPE) gate.feedGyro(e.values[0], e.values[1], e.values[2], System.currentTimeMillis())
            else { upsideDownNow = upsideDown(upsideDownNow, e.values[0]); gate.feed(e.values[0], e.values[1], e.values[2], System.currentTimeMillis()) }
            if (was) handler.post { refresh() }
        }
        override fun onAccuracyChanged(s: android.hardware.Sensor?, a: Int) {}
    }

    override fun onUserInteraction() { gate.poke(System.currentTimeMillis()); if (blackout.visibility == View.VISIBLE) refresh() }

    override fun onStop() {
        super.onStop()
        getSystemService(android.hardware.SensorManager::class.java).unregisterListener(motion)
        scope?.cancel(); scope = null
        handler.removeCallbacks(tick)
        // The rig keeps running when the app is left or the screen locks, so host.local can always reach the phone and Start Show
        // starts it (0.15 turned the camera off here, and a locked phone dropped off host.local). Swipe the app away to end it.
    }

    /** Start and stop the camera and the control room for what this phone does (Camera / Control room / Both). */
    private fun applyRole() {
        val r = role()
        if (r.films) startForegroundService(RigService.intent(this, RigService.ACTION_START).putExtra("dump", intent.getBooleanExtra("dump", false)))
        else if (RigHub.service != null) stopService(RigService.intent(this, RigService.ACTION_STOP))
        if (r.hosts) startForegroundService(HubService.intent(this, HubService.ACTION_START))
        else if (HubHolder.running) stopService(HubService.intent(this, HubService.ACTION_STOP))
        controlBtn.text = if (r.hosts) "Control room" else "Control room..."
        if (!r.films) showControl(true)
        else if (!r.hosts && controlShown) showControl(false)
    }

    private fun showControl(on: Boolean) {
        controlShown = on
        controlView.visibility = if (on) View.VISIBLE else View.GONE
        root.visibility = if (on) View.GONE else View.VISIBLE        // the monitor surface goes away with it (no decoding behind the tiles)
        if (on) controlView.refresh()
        refresh()
    }

    /** What this phone does at a show. Remembered. The first time it hosts, how to set up the hotspot. */
    private fun chooseRole() {
        val roles = Role.values()
        val current = role()
        AlertDialog.Builder(this).setTitle("This phone is the...")
            .setSingleChoiceItems(roles.map { it.label }.toTypedArray(), roles.indexOf(current)) { d, i ->
                d.dismiss()
                val pick = roles[i]
                if (pick == current) return@setSingleChoiceItems
                val apply = {
                    prefs().edit().putString(Role.PREF, pick.name).apply()
                    RigHub.uplink?.networkChanged()
                    applyRole()
                    if (pick.hosts) showControl(true)
                    if (pick.hosts && !prefs().getBoolean("hub_help_seen", false)) { prefs().edit().putBoolean("hub_help_seen", true).apply(); showHelp() }
                }
                if (!pick.films && RigHub.recording.value)
                    AlertDialog.Builder(this).setMessage("This phone is recording. Stop its recording and make it the control room only?")
                        .setPositiveButton("Stop and switch") { _, _ -> apply() }.setNegativeButton("Cancel", null).show()
                else apply()
            }.setNegativeButton("Cancel", null).show()
    }

    private fun showHelp() {
        AlertDialog.Builder(this).setTitle("Phones-only setup").setMessage(SETUP_HELP).setPositiveButton("OK", null).show()
    }

    @Deprecated("Activity back handling")
    override fun onBackPressed() {
        if (controlShown && role().films) showControl(false) else super.onBackPressed()
    }

    private fun editDestination() {
        val server = EditText(this).apply { hint = "http://host.local or the Pi's address"; setSingleLine(); setText(prefs().getString("server", RigService.DEFAULT_SERVER)) }
        val box = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(40, 10, 40, 0); addView(TextView(context).apply { text = "host.local address" }); addView(server) }
        AlertDialog.Builder(this).setTitle("Settings").setView(box)
            .setPositiveButton("Save") { _, _ -> prefs().edit().putString("server", server.text.toString().trim().ifEmpty { RigService.DEFAULT_SERVER }).apply(); RigHub.uplink?.networkChanged(); refresh() }
            .setNegativeButton("Cancel", null).show()
    }

    private fun setZoom(z: Float) {
        val svc = RigHub.service
        if (svc != null) svc.applyZoom(z) else { RigHub.zoom = z; RigHub.camera?.setZoom(z) }
        refresh()
    }

    private fun refresh() {
        val rec = RigHub.recording.value
        val on = RigHub.running.value
        val send = RigHub.sendState.value
        val camOk = checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        val notice = RigPolicy.missingPermissionNotice(camOk, true) ?: RigHub.notice.value
        val flowing = RigHub.videoFlowing.value
        liveBar.visibility = if (isLive(send, flowing)) View.VISIBLE else View.INVISIBLE
        val secs = if (rec && RigHub.recSince > 0) (System.currentTimeMillis() - RigHub.recSince) / 1000 else 0L
        val connected = System.currentTimeMillis() - RigHub.lastContactMs < 10_000
        val wifi = wifiNow()
        if (connected && wifi != null && wifi.onWifi) rememberGoodWifi(wifi)
        status.text = if (!on && notice == null) "starting camera..." else phoneStatus(rec, secs, connected, RigHub.everConnected, notice, RigHub.liveOn.value)
        status.setTextColor(if (rec) Color.rgb(255, 120, 120) else Color.WHITE)
        status.background = rounded(if (rec) Color.rgb(70, 20, 24) else Color.rgb(34, 34, 34))
        val warn = controlRoomWarning(connected, RigHub.everConnected, rec, wifi, goodWifi())
        flipCard.visibility = if (upsideDownNow) View.VISIBLE else View.GONE
        warnCard.visibility = if (warn != null) View.VISIBLE else View.GONE
        warn?.let { warnCard.text = it }
        featuredBox.visibility = if (connected && RigHub.onAir.value) View.VISIBLE else View.GONE
        // the Control room button only where there is none on this Wi-Fi to reach (a phone that is the control room keeps it to open it)
        controlBtn.visibility = if (role().hosts || !connected) View.VISIBLE else View.GONE
        // tally: a red frame round the whole screen while this camera is on the TVs (visible from across the room)
        // drawn on its own layer above everything (2026-11-19: as the root's background the preview and side panel covered most of it)
        tally.visibility = if (connected && RigHub.onAir.value && !controlShown) View.VISIBLE else View.GONE
        val bm = getSystemService(android.os.BatteryManager::class.java)
        val freeBytes = android.os.StatFs(android.os.Environment.getExternalStorageDirectory().path).availableBytes
        val nudge = listOfNotNull(
            batteryNudge(bm.getIntProperty(android.os.BatteryManager.BATTERY_PROPERTY_CAPACITY), bm.isCharging),
            storageNudge(freeBytes / 1e9, storageMinutesLeft(freeBytes)),
        ).joinToString("\n\n").ifEmpty { null }
        nudgeCard.visibility = if (nudge != null) View.VISIBLE else View.GONE
        nudge?.let { nudgeCard.text = it }
        // the control-room screen is in someone's hand: it never goes black
        val still = gate.isStill(System.currentTimeMillis()) && !controlShown
        val needsAttention = warn != null || nudge != null || upsideDownNow     // the upside-down card keeps the screen lit
        blackout.visibility = if (still && !needsAttention) View.VISIBLE else View.GONE
        window.attributes = window.attributes.also { it.screenBrightness = screenBrightnessFor(still, needsAttention) }
        val feat = RigHub.featured.value
        val canFeature = featureAvailable(connected, RigHub.showOn.value, feat, RigHub.liveOn.value)
        featureBtn.isEnabled = canFeature
        featureBtn.text = when {
            feat -> "★ FEATURED\ntap to stop"
            !canFeature -> "★ Feature me\n" + if (!connected) "not connected" else "waiting for the show"
            else -> "★ Feature me"
        }
        featureBtn.background = rounded(if (feat) Color.rgb(255, 215, 122) else if (canFeature) Color.rgb(60, 60, 60) else Color.rgb(32, 32, 32))
        featureBtn.setTextColor(if (feat) Color.BLACK else if (canFeature) Color.WHITE else Color.rgb(110, 110, 110))
        // light the lens the camera is really at (it may have been changed from the iPad), hide steps it doesn't have
        val lit = ZoomPolicy.litPreset(RigHub.camera?.zoomRatio() ?: RigHub.zoom)
        val range = RigHub.camera?.zoomRange()
        for ((z, b) in zoomButtons) {
            b.background = rounded(if (z == lit) Color.rgb(235, 235, 235) else Color.TRANSPARENT, 30f)
            b.setTextColor(if (z == lit) Color.BLACK else Color.rgb(200, 200, 200))
            b.visibility = if (ZoomPolicy.isOffered(z, range)) View.VISIBLE else View.GONE
        }
    }
}
