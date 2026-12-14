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
    fun startStream(dest: String, latencyMs: Int)
    fun stopStream()
    fun requestKeyframe()
    /** "1920x1080" once the stream encoder runs, else null. */
    fun streamSize(): String?
    /** Remember the size the Video Streamer server wants; used the next time the camera starts. */
    fun wantSize(size: String)
    /** The Pi's wish: no live stream path (4K file only). Applied when the camera is not recording; the same wish arrives every poll. */
    fun wantRecordOnly(on: Boolean) {}
    fun startRecording()
    fun stopRecording()
    /** What the Pi said about recording in its last reply (false = the show is over). */
    fun recordWanted(want: Boolean?) {}
    fun setZoom(z: Float)
    /** Hold-to-zoom: crop the stream only (the 4K file stays wide). */
    fun crop(x: Float, y: Float, scale: Float, rampMs: Long)
    fun zoomRange(): ClosedFloatingPointRange<Float>?
    fun snapshot(): ByteArray?
    /** Delete our finished recordings (prototype clean-up). Runs off the uplink thread. */
    fun purge()
    /** Name of the file being written now, or null. */
    fun currentRecording(): String?
    /** 0.32+: whom the tracker should follow now; an empty list (or none) = stop tracking. Called with every reply, so it must change nothing when the list is the same. */
    fun trackInit(people: List<org.videostreamer.app.tracker.TrackInit>) {}
}

/**
 * Talks to the Video Streamer server with a long-poll: the phone posts its status and the server holds the answer until something changes for
 * this phone (go on air / off air, a command) or 4 s pass, so a tap on the iPad reaches the phone in well under 100 ms and the
 * status stays fresh. Photos go on their own thread. Falls back to the old 5 s /api/phone/report against an older server.
 * No inbound port. If the server is unreachable nothing changes on the phone: recording and an existing stream just carry on.
 */
class Uplink(private val ctx: Context, private val host: UplinkHost, private val baseUrl: () -> String,
             /** Control rooms found on this network (NSD, the Wi-Fi gateway), tried after the typed address. */
             discovered: () -> List<String> = { emptyList() },
             /** This phone's own control room (role Both): the only address then. */
             pinned: () -> String? = { null }) : SensorEventListener {
    @Volatile private var running = false
    private var thread: Thread? = null
    private val trend = BatteryTrend()
    private val id = phoneId(Build.MODEL, Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ANDROID_ID) ?: "")
    @Volatile private var gravity: FloatArray? = null
    @Volatile private var refGravity: FloatArray? = null
    @Volatile private var snapEverySec = 60
    @Volatile private var snapNow = false
    private var lastSnapMs = 0L
    private var snapThread: Thread? = null
    private var pollSupported = true
    private var lastDest: String? = null
    private var lastWant: Boolean? = null
    private var lastRecStartMs = 0L
    private var lastRecWant: Boolean? = null
    @Volatile private var featurePressedAt = 0L
    private val store: KeyValueStore = PrefsStore(ctx)
    private val book = ServerBook(baseUrl, store, discovered, pinned)
    /** The phone changed Wi-Fi: try the preferred address first again. */
    fun networkChanged() = book.networkChanged()
    private val offload = OffloadManager(ctx, store, gate = { uploadGate() })
    @Volatile private var filesCache: List<SavedFile> = emptyList()
    private var filesAtMs = 0L
    @Volatile private var lastPct = 100
    @Volatile private var lastCharging = false
    @Volatile private var lastThermal = 0

    private fun uploadGate() = uploadAllowed(lastThermal, host.sending())

    /** Our files, re-read from MediaStore at most every 10 s (a report goes out every few seconds). */
    private fun files(): List<SavedFile> {
        val now = System.currentTimeMillis()
        if (now - filesAtMs > 10_000) { filesCache = RecordingStore.list(ctx); filesAtMs = now }
        return filesCache
    }

    /** The iPad asked us to delete one file. Off the uplink thread; every guard is in [deleteVerdict]. */
    private fun deleteFile(c: UplinkCommand) {
        val id = c.id?.toLongOrNull(); val size = c.size?.toLongOrNull(); val name = c.name
        if (id == null || size == null || name == null) return
        Thread({
            val f = RecordingStore.list(ctx).firstOrNull { it.id == id }
            val why = RecordingStore.deleteOne(ctx, id, name, size, host.currentRecording(), f?.let { offload.copiedSha(it) }, c.force == "1")
            Log.i(TAG, "delete $name: ${why ?: "deleted"}"); filesAtMs = 0
        }, "delete").also { it.isDaemon = true }.start()
    }

    /** The Feature me button: toggle, and tell the Video Streamer server now rather than at the end of the current long-poll. */
    fun pressFeature() {
        RigHub.featured.value = !RigHub.featured.value
        featurePressedAt = System.currentTimeMillis()
        Thread({
            try {
                post("/api/phone/report", status().toJson().toByteArray(), "application/json")?.let { parseReply(String(it)) }?.let { handle(it) }
            } catch (e: Exception) { Log.d(TAG, "feature: ${e.message}") }
        }, "uplink-feature").also { it.isDaemon = true }.start()
    }

    fun start() {
        if (running) return
        running = true
        val sm = ctx.getSystemService(SensorManager::class.java)
        (sm.getDefaultSensor(Sensor.TYPE_GRAVITY) ?: sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER))?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_NORMAL) }
        thread = Thread({ loop() }, "uplink").also { it.isDaemon = true; it.start() }
        snapThread = Thread({ snapLoop() }, "uplink-snap").also { it.isDaemon = true; it.start() }
    }

    fun stop() {
        running = false
        ctx.getSystemService(SensorManager::class.java).unregisterListener(this)
        thread?.interrupt(); thread = null
        snapThread?.interrupt(); snapThread = null
        offload.stop()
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
            val ok = try { tick() } catch (e: InterruptedException) { break } catch (e: Exception) { Log.w(TAG, "uplink: ${e.message}"); false }
            if (ok) { RigHub.lastContactMs = System.currentTimeMillis(); RigHub.everConnected = true }
            // a long-poll that answered is immediately followed by the next one; errors and the old protocol wait a bit
            val pause = if (!ok) 2000L else if (pollSupported) 0L else 5000L
            if (pause > 0) try { Thread.sleep(pause) } catch (e: InterruptedException) { break }
        }
    }

    private fun tick(): Boolean {
        val body = status().toJson().toByteArray()
        var raw = if (pollSupported) post(pollPath(POLL_WAIT_S), body, "application/json", readTimeoutMs = (POLL_WAIT_S + 6) * 1000) else null
        if (raw == null && pollSupported && lastCode == 404) { pollSupported = false; Log.i(TAG, "server has no long-poll: using reports") }
        if (raw == null && !pollSupported) raw = post("/api/phone/report", body, "application/json")
        val reply = raw?.let { parseReply(String(it)) } ?: return false
        handle(reply)
        return true
    }

    /** Act on a reply (from the long-poll, or the quick report a Feature me press sends). */
    @Synchronized private fun handle(reply: UplinkReply) {
        reply.addresses?.let { book.learn(it) }                   // every address the Pi answers on: next time on another Wi-Fi we know where to look
        val f = featureAfterReply(RigHub.featured.value, reply.featured, System.currentTimeMillis(), featurePressedAt)
        if (f != RigHub.featured.value) { Log.i(TAG, "server: featured=$f"); RigHub.featured.value = f }
        if (reply.record != RigHub.showOn.value) RigHub.showOn.value = reply.record
        if (reply.live != RigHub.liveOn.value) RigHub.liveOn.value = reply.live
        reply.onAir?.let { if (it != RigHub.onAir.value) RigHub.onAir.value = it }
        snapEverySec = reply.snapshotEvery
        host.trackInit(reply.trackInit ?: emptyList())
        reply.size?.let { host.wantSize(it) }
        reply.recordOnly?.let { host.wantRecordOnly(it) }
        val follows = reply.record != null          // a 0.17+ server says record as a state; its rec_* commands are only for old apps
        for (c in reply.commands) when (c.cmd) {
            "rec_start" -> if (!follows) host.startRecording()
            "rec_stop" -> if (!follows) host.stopRecording()
            "zoom" -> c.value?.let { host.setZoom(it.toFloat()) }
            "crop" -> host.crop((c.x ?: 0.5).toFloat(), (c.y ?: 0.5).toFloat(), (c.scale ?: 1.0).toFloat(), ((c.rampS ?: 0.0) * 1000).toLong())
            "snapshot" -> snapNow = true
            "set_snapshot_every" -> c.seconds?.let { snapEverySec = it }
            "level" -> refGravity = gravity
            "keyframe" -> host.requestKeyframe()
            "purge" -> host.purge()
            "delete" -> deleteFile(c)
        }
        reply.collect?.let { offload.offer(it, host.currentRecording()) }
        val now = System.currentTimeMillis()
        host.recordWanted(reply.record)
        val ra = recordAction(reply.record, host.recording(), host.cameraOn(), now, lastRecStartMs)
        if (reply.record != lastRecWant || ra != RecordAction.None) {
            Log.i(TAG, "server: record=${reply.record} recording=${host.recording()} -> $ra"); lastRecWant = reply.record
        }
        when (ra) {
            RecordAction.Start -> { lastRecStartMs = now; host.startRecording() }
            RecordAction.Stop -> host.stopRecording()
            RecordAction.None -> {}
        }
        val a = streamAction(reply.stream, reply.streamTo, host.sending(), lastDest, host.cameraOn())
        if (reply.stream != lastWant || a != StreamAction.None) {
            Log.i(TAG, "server: stream=${reply.stream} to=${reply.streamTo} camera=${host.cameraOn()} sending=${host.sending()} -> $a")
            lastWant = reply.stream
        }
        when (a) {
            is StreamAction.Start -> { lastDest = a.dest; host.startStream(a.dest, reply.srtLatencyMs) }
            StreamAction.Stop -> { lastDest = null; host.stopStream() }
            StreamAction.None -> {}
        }
    }

    private fun snapLoop() {
        while (running) {
            try {
                val now = System.currentTimeMillis()
                val every = snapEverySec
                if (snapNow || (every > 0 && now - lastSnapMs >= every * 1000L)) {
                    snapNow = false
                    lastSnapMs = now
                    host.snapshot()?.let { post("/api/phone/snapshot?id=$id", it, "image/jpeg") }
                }
                Thread.sleep(250)
            } catch (e: InterruptedException) { break } catch (e: Exception) { Log.d(TAG, "snapshot: ${e.message}") }
        }
    }

    private fun status(): StatusReport {
        val bm = ctx.getSystemService(BatteryManager::class.java)
        val pct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        val charging = bm.isCharging
        trend.add(System.currentTimeMillis(), pct, charging)
        lastPct = pct; lastCharging = charging
        val bat = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val temp = bat?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Int.MIN_VALUE)?.takeIf { it != Int.MIN_VALUE }?.let { it / 10.0 }
        val free = StatFs(Environment.getExternalStorageDirectory().path).availableBytes
        @Suppress("DEPRECATION") val wi = ctx.applicationContext.getSystemService(WifiManager::class.java)?.connectionInfo
        lastThermal = ctx.getSystemService(PowerManager::class.java).currentThermalStatus
        val cur = host.currentRecording()
        val g = gravity
        val tilt = if (g != null) tiltDegrees(refGravity, g)?.toInt() else null
        return StatusReport(
            id, Build.MODEL, BuildConfigVersion.NAME, pct, charging, if (charging) null else trend.minutesLeft(pct), temp,
            ctx.getSystemService(PowerManager::class.java).currentThermalStatus, free / 1e9, storageMinutesLeft(free),
            wi?.rssi?.takeIf { it > -127 }, wi?.linkSpeed?.takeIf { it > 0 },
            host.recording(), host.recSeconds(), host.sending(), host.streamOk(), host.zoom(), tilt, "landscape", host.notice(),
            host.streamSize(), host.zoomRange()?.start, host.zoomRange()?.endInclusive, RigHub.featured.value,
            if (charging) trend.chargeRatePerHour() else null,
            reportableFiles(files(), cur) { f -> store.get("sha|" + fileKey(f.id, f.name, f.sizeBytes)) }, offload.uploads(),
            totalGb = StatFs(Environment.getExternalStorageDirectory().path).totalBytes / 1e9,
            mic = org.videostreamer.app.camera.Recorder4k.hasMic(ctx),
            encMs = RigHub.encoder?.encMeter?.medianMs(android.os.SystemClock.uptimeMillis()),
            sendMs = RigHub.sendMeter?.medianMs(android.os.SystemClock.uptimeMillis()),
            encMode = RigHub.encoder?.encMode?.takeIf { it != "none" },
        )
    }

    @Volatile private var lastCode = 0

    /** Photos and tracker positions are side traffic: their answers (a 404 from an older server, a failure) must never change how the status long-poll behaves. */
    private fun quiet(path: String) = path.contains("snapshot") || path.contains("/track")

    // 0.32: the tracker's positions, on their own thread so a slow network never holds the tracker; only the newest waits (older ones are stale).
    private val trackWaiting = java.util.concurrent.atomic.AtomicReference<ByteArray?>(null)
    @Volatile private var trackThread: Thread? = null

    /** Send the tracker's latest positions to the control room (POST /api/phone/track). Never blocks; a position that has to wait is replaced by a newer one. */
    fun offerTrack(fixes: List<org.videostreamer.app.tracker.TrackFix>) {
        trackWaiting.set(trackBody(id, fixes))
        synchronized(this) {
            if (trackThread?.isAlive == true) return
            trackThread = Thread({
                while (running) {
                    val body = trackWaiting.getAndSet(null)
                    if (body == null) { try { Thread.sleep(40) } catch (e: InterruptedException) { break }; continue }
                    try { post("/api/phone/track", body, "application/json", readTimeoutMs = 1500) } catch (e: Exception) { Log.d(TAG, "track: ${e.message}") }
                }
            }, "uplink-track").also { it.isDaemon = true; it.start() }
        }
    }
    /** Try the addresses in order (what worked last, what was typed, what the Pi taught us). Only a connection that fails moves on to the next one;
     *  once a server has answered, that is the answer. The first gets the usual 3 s to connect, the rest 1.5 s. */
    private fun post(path: String, body: ByteArray, type: String, readTimeoutMs: Int = 5000): ByteArray? {
        var first = true
        val r = tryInOrder(book.candidates(), { base ->
            val ms = if (first) 3000 else 1500; first = false
            postTo(base, path, body, type, readTimeoutMs, ms)
        }, { book.worked(it) })
        if (r == null && !quiet(path)) lastCode = -1
        return r?.body
    }

    /** null = could not connect (nothing was sent). Otherwise the server answered: code and body (null body on an HTTP error); code -1 = it failed after we sent. */
    private fun postTo(base: String, path: String, body: ByteArray, type: String, readTimeoutMs: Int, connectMs: Int): PostResult? {
        val c = try { URL(base.trimEnd('/') + path).openConnection() as HttpURLConnection } catch (e: Exception) { Log.d(TAG, "post $path: ${e.message}"); return null }
        try {
            c.requestMethod = "POST"; c.doOutput = true; c.connectTimeout = connectMs; c.readTimeout = readTimeoutMs
            c.setRequestProperty("Content-Type", type); c.setFixedLengthStreamingMode(body.size)
            c.connect()
        } catch (e: Exception) { Log.d(TAG, "post $base$path: ${e.message}"); c.disconnect(); return null }
        return try {
            c.outputStream.use { it.write(body) }
            val code = c.responseCode
            if (!quiet(path)) lastCode = code
            PostResult(code, if (code in 200..299) c.inputStream.use { it.readBytes() } else null)
        } catch (e: Exception) {
            Log.d(TAG, "post $base$path: ${e.message}"); if (!quiet(path)) lastCode = -1; PostResult(-1, null)
        } finally { c.disconnect() }
    }

    companion object { const val TAG = "VSUplink" }
}

object BuildConfigVersion { const val NAME = "0.32" }      // keep in step with versionName in app/build.gradle.kts
