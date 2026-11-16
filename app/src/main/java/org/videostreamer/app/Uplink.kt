package org.videostreamer.app

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.Environment
import android.os.PowerManager
import android.os.StatFs
import android.provider.Settings
import android.util.Log
import java.net.HttpURLConnection
import java.net.URL

/** What the Uplink needs from the service. Everything here is called from the uplink thread. */
interface UplinkHost {
    fun cameraOn(): Boolean
    fun recording(): Boolean
    fun recSeconds(): Int
    fun sending(): Boolean
    fun streamOk(): Boolean
    fun zoom(): Float
    fun notice(): String?
    fun startStream(dest: String)
    fun stopStream()
    fun startRecording()
    fun stopRecording()
    fun setZoom(z: Float)
    fun snapshot(): ByteArray?
}

/**
 * Talks to host.local every 5 s: sends the phone's status, gets back the stream target, whether to stream, and one-shot commands.
 * No inbound port. If the server is unreachable nothing changes on the phone: recording and an existing stream just carry on.
 */
class Uplink(private val ctx: Context, private val host: UplinkHost, private val baseUrl: () -> String) : SensorEventListener {
    @Volatile private var running = false
    private var thread: Thread? = null
    private val trend = BatteryTrend()
    private val id = phoneId(Build.MODEL, Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ANDROID_ID) ?: "")
    @Volatile private var gravity: FloatArray? = null
    @Volatile private var refGravity: FloatArray? = null
    private var snapEverySec = 60
    private var lastSnapMs = 0L
    private var lastDest: String? = null
    /** Set when a person pressed Stop on the phone: the server may not restart the stream until the next Start. */
    @Volatile var streamSuppressed = false

    fun start() {
        if (running) return
        running = true
        val sm = ctx.getSystemService(SensorManager::class.java)
        (sm.getDefaultSensor(Sensor.TYPE_GRAVITY) ?: sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER))?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_NORMAL) }
        thread = Thread({ loop() }, "uplink").also { it.isDaemon = true; it.start() }
    }

    fun stop() {
        running = false
        ctx.getSystemService(SensorManager::class.java).unregisterListener(this)
        thread?.interrupt(); thread = null
    }

    override fun onSensorChanged(e: SensorEvent) {
        val v = e.values.clone()
        // gentle low-pass so a bump does not read as "tipped over"
        val g = gravity; gravity = if (g == null) v else FloatArray(3) { g[it] * 0.9f + v[it] * 0.1f }
        if (refGravity == null) refGravity = gravity
    }
    override fun onAccuracyChanged(s: Sensor?, a: Int) {}

    private fun loop() {
        while (running) {
            try { tick() } catch (e: InterruptedException) { break } catch (e: Exception) { Log.w(TAG, "uplink: ${e.message}") }
            try { Thread.sleep(5000) } catch (e: InterruptedException) { break }
        }
    }

    private fun tick() {
        val reply = post("/api/phone/report", status().toJson().toByteArray(), "application/json")?.let { parseReply(String(it)) } ?: return
        snapEverySec = reply.snapshotEvery
        var snapNow = false
        for (c in reply.commands) when (c.cmd) {
            "rec_start" -> host.startRecording()
            "rec_stop" -> host.stopRecording()
            "zoom" -> c.value?.let { host.setZoom(it.toFloat()) }
            "snapshot" -> snapNow = true
            "set_snapshot_every" -> c.seconds?.let { snapEverySec = it }
            "level" -> refGravity = gravity
        }
        when (val a = streamAction(reply.stream, reply.streamTo, host.sending(), lastDest, host.cameraOn(), streamSuppressed)) {
            is StreamAction.Start -> { lastDest = a.dest; host.startStream(a.dest) }
            StreamAction.Stop -> { lastDest = null; host.stopStream() }
            StreamAction.None -> {}
        }
        val now = System.currentTimeMillis()
        if (snapNow || (snapEverySec > 0 && now - lastSnapMs >= snapEverySec * 1000L)) {
            lastSnapMs = now
            host.snapshot()?.let { post("/api/phone/snapshot?id=$id", it, "image/jpeg") }
        }
    }

    private fun status(): StatusReport {
        val bm = ctx.getSystemService(BatteryManager::class.java)
        val pct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        val charging = bm.isCharging
        trend.add(System.currentTimeMillis(), pct, charging)
        val bat = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val temp = bat?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Int.MIN_VALUE)?.takeIf { it != Int.MIN_VALUE }?.let { it / 10.0 }
        val free = StatFs(Environment.getExternalStorageDirectory().path).availableBytes
        @Suppress("DEPRECATION") val wi = ctx.applicationContext.getSystemService(WifiManager::class.java)?.connectionInfo
        val g = gravity
        val tilt = if (g != null) tiltDegrees(refGravity, g)?.toInt() else null
        return StatusReport(
            id, Build.MODEL, BuildConfigVersion.NAME, pct, charging, if (charging) null else trend.minutesLeft(pct), temp,
            ctx.getSystemService(PowerManager::class.java).currentThermalStatus, free / 1e9, storageMinutesLeft(free),
            wi?.rssi?.takeIf { it > -127 }, wi?.linkSpeed?.takeIf { it > 0 },
            host.recording(), host.recSeconds(), host.sending(), host.streamOk(), host.zoom(), tilt, "landscape", host.notice(),
        )
    }

    private fun post(path: String, body: ByteArray, type: String): ByteArray? {
        val c = URL(baseUrl().trimEnd('/') + path).openConnection() as HttpURLConnection
        return try {
            c.requestMethod = "POST"; c.doOutput = true; c.connectTimeout = 3000; c.readTimeout = 5000
            c.setRequestProperty("Content-Type", type); c.setFixedLengthStreamingMode(body.size)
            c.outputStream.use { it.write(body) }
            if (c.responseCode in 200..299) c.inputStream.use { it.readBytes() } else null
        } catch (e: Exception) { Log.d(TAG, "post $path: ${e.message}"); null } finally { c.disconnect() }
    }

    companion object { const val TAG = "VSUplink" }
}

object BuildConfigVersion { const val NAME = "0.12" }
