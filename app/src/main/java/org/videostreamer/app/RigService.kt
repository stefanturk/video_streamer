package org.videostreamer.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Environment
import android.os.Handler
import android.os.PowerManager
import android.os.StatFs
import android.os.Looper
import android.util.Log
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import java.io.FileOutputStream
import org.videostreamer.app.camera.RecState
import org.videostreamer.app.hub.NsdFinder
import org.videostreamer.app.hub.Role
import org.videostreamer.app.camera.Recorder4k
import org.videostreamer.app.camera.RigCamera
import org.videostreamer.app.stream.EncodedFrameQueue
import org.videostreamer.app.stream.SendState
import org.videostreamer.app.stream.RealSrtTransport
import org.videostreamer.app.stream.SnapshotMaker
import org.videostreamer.app.tracker.TrackInit
import org.videostreamer.app.tracker.TrackerRunner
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
    private val recordLatch = RecordLatch()
    @Volatile private var lastFrameMs = 0L
    private var wakeLock: PowerManager.WakeLock? = null
    private val wifiLocks = mutableListOf<WifiManager.WifiLock>()
    private var wifiCallback: ConnectivityManager.NetworkCallback? = null
    private val cameraRetry = CameraRetry(3)
    private val snapshots = SnapshotMaker({ sizePart(0) }, { sizePart(1) })
    private var uplink: Uplink? = null

    // 0.32: the on-device tracker. It exists only while the control room asks for it (the Follow switch is on and someone is tagged) and the live
    // encoder runs; with no list it is released, so a phone nobody asked costs and does exactly what it did before.
    @Volatile private var tracker: TrackerRunner? = null
    private fun setTracker(people: List<TrackInit>) {
        val enc = encoder
        if (people.isEmpty() || enc == null || boundRecOnly) {
            tracker?.let { tracker = null; try { it.release() } catch (_: Exception) {} }
            return
        }
        val t = tracker ?: try {
            TrackerRunner(sizePart(0), sizePart(1), cropActive = { enc.cropActive() }, send = { fixes -> uplink?.offerTrack(fixes) })
                .also { tracker = it; enc.requestKeyframe() }
        } catch (e: Exception) { Log.w(TAG, "tracker could not start: ${e.message}"); return }
        t.setPeople(people)
    }
    private var finder: NsdFinder? = null
    private fun sizePart(i: Int) = encoder?.configuredSize?.substringBefore(' ')?.split('x')?.getOrNull(i)?.toIntOrNull() ?: if (i == 0) 1280 else 720

    private fun startUplink() {
        if (uplink != null) return
        val host = object : UplinkHost {
            override fun cameraOn() = bound
            override fun recording() = RigHub.recording.value
            override fun recSeconds() = if (RigHub.recSince > 0) ((System.currentTimeMillis() - RigHub.recSince) / 1000).toInt() else 0
            override fun sending() = RigHub.sendState.value != null
            override fun streamOk() = RigHub.sendState.value is SendState.Connected && RigHub.videoFlowing.value
            override fun zoom() = RigHub.camera?.zoomRatio() ?: RigHub.zoom
            override fun zoomRange() = RigHub.camera?.zoomRange()
            override fun notice() = RigHub.notice.value
            override fun startStream(dest: String, latencyMs: Int) { main.post { this@RigService.startStream(dest, latencyMs) } }
            override fun requestKeyframe() { encoder?.requestKeyframe() }
            override fun crop(x: Float, y: Float, scale: Float, rampMs: Long) { encoder?.crop(x, y, scale, rampMs) }
            override fun streamSize() = encoder?.configuredSize?.substringBefore(' ')?.takeIf { it.contains('x') }
            override fun wantSize(size: String) { getSharedPreferences("vs", MODE_PRIVATE).edit().putString("stream_size", size).apply() }
            override fun wantRecordOnly(on: Boolean) {
                if (getSharedPreferences("vs", MODE_PRIVATE).getBoolean("record_only", false) != on)
                    getSharedPreferences("vs", MODE_PRIVATE).edit().putBoolean("record_only", on).apply()
                main.post { applyRecordOnly(on) }
            }
            override fun stopStream() { main.post { this@RigService.stopStream() } }
            override fun startRecording() { main.post { this@RigService.startRecording() } }
            override fun stopRecording() { main.post { recorder?.stop() } }
            override fun recordWanted(want: Boolean?) { if (want == false) recordLatch.reset() }
            override fun setZoom(z: Float) { main.post { applyZoom(z) } }
            override fun snapshot() = if (boundRecOnly) (if (stillsOk) stills.jpeg() else null) else snapshots.jpeg()
            override fun currentRecording(): String? = recorder?.currentName
            override fun trackInit(people: List<TrackInit>) { main.post { setTracker(people) } }
            override fun purge() { Thread({ RecordingStore.purge(this@RigService, recorder?.currentName) }, "purge").start() }
        }
        Thread({ RecordingStore.finishOrphans(this@RigService, recorder?.currentName) }, "finish-orphans").also { it.isDaemon = true }.start()
        val prefs = getSharedPreferences("vs", MODE_PRIVATE)
        val nsd = NsdFinder(this).also { it.start() }; finder = nsd
        uplink = Uplink(this, host, { prefs.getString("server", DEFAULT_SERVER) ?: DEFAULT_SERVER },
            // no the Video Streamer server (phones only, on a hotspot): a control room found by NSD, or the hotspot phone itself (the Wi-Fi gateway)
            discovered = { nsd.found() + listOfNotNull(gatewayUrl()) },
            pinned = { if (Role.parse(prefs.getString(Role.PREF, null)) == Role.BOTH) "http://127.0.0.1:$HUB_PORT" else null },
        ).also { it.start() }
        RigHub.uplink = uplink
    }

    @Suppress("DEPRECATION")
    private fun gatewayUrl(): String? = try {
        candidateGatewayUrl(applicationContext.getSystemService(WifiManager::class.java)?.dhcpInfo?.gateway ?: 0)
    } catch (e: Exception) { null }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        when (intent?.action) {
            ACTION_START -> startRig(intent.getBooleanExtra("dump", false))
            ACTION_REC_START -> { if (camera == null) startRig(false); startRecording() }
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
        startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA or
            // Android 14 refuses the microphone type without the permission, so only name it when we hold it.
            (if (org.videostreamer.app.camera.Recorder4k.hasMic(this)) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0))
        val enc = StreamEncoder { f -> lastFrameMs = System.currentTimeMillis(); snapshots.offer(f); dump?.write(f.data); RigHub.monitor?.feed(f); tracker?.feed(f); streamQueue?.offer(f) }
        encoder = enc; RigHub.encoder = enc
        if (dumpStream) dump = FileOutputStream(java.io.File(getExternalFilesDir(null), "stream_debug.h264"))
        // stream size is chosen when the camera starts (changing it means a rebind, which would cut the 4K file)
        val cam = RigCamera(this, this, previewTarget(getSharedPreferences("vs", MODE_PRIVATE).getString("stream_size", null)))
        camera = cam; RigHub.camera = cam; RigHub.service = this
        val rec = Recorder4k(this, cam.videoCapture)
        recorder = rec
        lifecycleScope.launchWhenStarted {
            rec.state.collect { st ->
                RigHub.recording.value = st is RecState.Recording
                RigHub.recSince = (st as? RecState.Recording)?.since ?: 0L
                if (st is RecState.Failed) { Log.e(TAG, "recording failed: ${st.message}"); RigHub.notice.value = "recording failed" }
            }
        }
        // "Keep out of the Stream" (2026-11-25): the Moto drops 4K frames while the always-on 1080p stream encoder also runs, so a kept-out
        // phone records its 4K file alone. The wish is saved, so a restart keeps it; wantRecordOnly changes it between recordings.
        boundRecOnly = getSharedPreferences("vs", MODE_PRIVATE).getBoolean("record_only", false)
        val surf = if (boundRecOnly) null else enc.surfaceProvider
        Log.i(TAG, "camera paths: ${if (surf == null) "4K file only" else "4K file + 1080p stream"}")
        val still = if (surf == null) cam.stillsUseCase(stills) else null      // no live encoder: the tile photo comes from a tiny camera output instead
        cam.bind(surf, { err ->
            Log.e(TAG, err)
            if (cameraRetry.shouldRetry()) main.postDelayed({ if (camera === cam) cam.bind(surf, { e -> Log.e(TAG, e) }, still, { onBound() }, { stillsOk = false }) }, 5000)
            else RigHub.notice.value = RigPolicy.CAMERA_ERROR
        }, still, { onBound() }, { Log.w(TAG, "this phone cannot make tile photos beside the 4K file: no photo while kept out"); stillsOk = false })
        acquireWake()       // the Pi must reach the phone with the screen off or another app in front, recording or not
        useWifi()
        startSafetyLoop()
        startUplink()
    }

    /**
     * Send everything over wifi, even when that wifi has no internet (the venue). Otherwise Android routes our traffic to
     * mobile data or a "better" network and the Video Streamer server is never found.
     */
    private fun useWifi() {
        if (wifiCallback != null) return
        val cm = getSystemService(ConnectivityManager::class.java)
        val req = NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build()
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(n: Network) { cm.bindProcessToNetwork(n); uplink?.networkChanged(); Log.i(TAG, "using wifi $n") }
            override fun onLost(n: Network) { if (cm.boundNetworkForProcess == n) cm.bindProcessToNetwork(null); Log.w(TAG, "wifi lost $n") }
        }
        try { cm.requestNetwork(req, cb); wifiCallback = cb } catch (e: Exception) { Log.e(TAG, "wifi request: ${e.message}") }
    }

    /** The one way to change the lens (phone buttons and the iPad). Saved, so a camera restart comes back at the same zoom. */
    fun applyZoom(z: Float) {
        RigHub.zoom = z
        getSharedPreferences("vs", MODE_PRIVATE).edit().putFloat("zoom", z).apply()
        RigHub.camera?.setZoom(z)
        Log.i(TAG, "zoom $z range=${RigHub.camera?.zoomRange()}")
    }

    @Volatile private var boundRecOnly = false
    @Volatile private var stillsOk = true
    private val stills = org.videostreamer.app.camera.StillMaker()

    /** Switch the camera between "4K file + live stream" and "4K file only". Rebinding ends a recording in progress, so only between
     *  recordings; the Pi repeats its wish on every poll, so a change asked for mid-recording is made right after it. */
    private fun applyRecordOnly(on: Boolean) {
        val cam = camera ?: return
        val enc = encoder ?: return
        if (!bound || on == boundRecOnly || recorder?.currentName != null) return
        boundRecOnly = on
        Log.i(TAG, "camera paths: ${if (on) "4K file only" else "4K file + 1080p stream"} (asked by the control room)")
        cam.bind(if (on) null else enc.surfaceProvider, { e -> Log.e(TAG, e) }, if (on) cam.stillsUseCase(stills) else null, { onBound() }, { stillsOk = false })
    }

    private fun onBound() {
        run {
            bound = true
            RigHub.zoom = getSharedPreferences("vs", MODE_PRIVATE).getFloat("zoom", RigHub.zoom)
            RigHub.camera?.setZoom(RigHub.zoom)          // a fresh bind starts at 1x: put the chosen lens back
            RigHub.running.value = true
            Log.i(TAG, "camera on")
            if (pendingRecord) { pendingRecord = false; startRecording() }
        }
    }

    private fun conditions(): Conditions {
        val st = StatFs(Environment.getExternalStorageDirectory().path)
        val bm = getSystemService(BatteryManager::class.java)
        val pm = getSystemService(PowerManager::class.java)
        return Conditions(st.availableBytes, bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY), pm.currentThermalStatus, bm.isCharging)
    }

    /** Every 5 s: apply the heat / battery / storage rules. Heat stops the stream first, the recording last. */
    private fun startSafetyLoop() {
        main.postDelayed(object : Runnable {
            override fun run() {
                RigHub.videoFlowing.value = System.currentTimeMillis() - lastFrameMs < 2000
                main.postDelayed(this, 1000)
            }
        }, 1000)
        main.postDelayed(object : Runnable {
            override fun run() {
                val c = conditions()
                for (a in RigPolicy.actions(c, RigHub.recording.value, RigHub.sendState.value != null)) when (a) {
                    Action.StopStream -> { Log.w(TAG, "policy: stop stream $c"); RigHub.notice.value = "stream stopped (heat or battery)"; stopStream() }
                    Action.StopRecording -> { Log.w(TAG, "policy: stop recording $c"); RigHub.notice.value = "recording stopped (storage, heat or battery)"; recordLatch.tripped(); recorder?.stop() }
                }
                // the Video Streamer server lost (walked off the Wi-Fi, Pi gone): keep recording. Someone will gather the phone and stop it by hand.
                // Only a person stops a recording: swipe the app away (onTaskRemoved) or an explicit record=false from the Video Streamer server.
                main.postDelayed(this, 5000)
            }
        }, 5000)
        main.postDelayed(object : Runnable {
            override fun run() {
                val enc = encoder ?: return
                val b = enc.bytesOut.get(); val kbps = (b - lastBytes) * 8 / 10 / 1000; lastBytes = b
                Log.i("VSStats", "enc=${enc.configuredSize} frames=${enc.framesOut.get()} stream_kbps=$kbps rec=${RigHub.recording.value} send=${RigHub.sendState.value?.javaClass?.simpleName} dropped=${streamQueue?.droppedCount} enc_ms=${enc.encMeter.medianMs(android.os.SystemClock.uptimeMillis())} send_ms=${RigHub.sendMeter?.medianMs(android.os.SystemClock.uptimeMillis())} mode=${enc.encMode} q=${streamQueue?.size}")
                main.postDelayed(this, 10_000)
            }
        }, 10_000)
    }

    private fun startStream(dest: String, latencyMs: Int = DEFAULT_SRT_LATENCY_MS) {
        stopStream()
        val host = dest.substringBefore(":").trim()
        val port = dest.substringAfter(":", "9000").trim().toIntOrNull() ?: 9000
        if (host.isEmpty()) { Log.e(TAG, "no stream destination"); return }
        val q = EncodedFrameQueue(30)
        streamQueue = q
        val meter = org.videostreamer.app.stream.LatencyMeter(); RigHub.sendMeter = meter
        sender = SrtSender(host, port, q, { RigHub.sendState.value = it }, { encoder?.requestKeyframe() },
            transportFactory = { RealSrtTransport(latencyMs) },
            onSend = { f -> meter.add(f.ptsUs, System.nanoTime() / 1000, android.os.SystemClock.elapsedRealtimeNanos() / 1000, android.os.SystemClock.uptimeMillis()) }).also { it.start() }
        Log.i(TAG, "stream to $host:$port")
    }

    private fun stopStream() {
        sender?.stop(); sender = null; streamQueue = null; RigHub.sendMeter = null
        RigHub.sendState.value = null
    }

    private fun startRecording() {
        if (!bound) { pendingRecord = true; return }
        if (!recordLatch.allows(conditions().charging)) { RigHub.notice.value = "recording stopped to protect the phone: plug it in, or it starts again with the next show"; return }
        conditions().let { RigPolicy.refuseStart(it.freeBytes, it.batteryPct, it.charging, it.thermal) }?.let { RigHub.notice.value = it; Log.w(TAG, "refused to record: $it"); return }
        RigHub.notice.value = null
        recorder?.start()?.onFailure { Log.e(TAG, "start failed: ${it.message}"); RigHub.notice.value = "could not start recording" }
        Log.i(TAG, "recording started")
    }

    /** CPU and wifi stay awake while the app runs (the camera is on anyway, so this costs little on top). */
    private fun acquireWake() {
        if (wakeLock?.isHeld != true)
            wakeLock = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "videostreamer:rig").apply { acquire(12 * 3600_000L) }
        if (wifiLocks.isEmpty()) {
            val wm = applicationContext.getSystemService(WifiManager::class.java)
            @Suppress("DEPRECATION") val modes = listOf(WifiManager.WIFI_MODE_FULL_HIGH_PERF, WifiManager.WIFI_MODE_FULL_LOW_LATENCY)
            for (m in modes) try { wifiLocks += wm.createWifiLock(m, "videostreamer:$m").apply { setReferenceCounted(false); acquire() } }
                catch (e: Exception) { Log.w(TAG, "wifi lock $m: ${e.message}") }
        }
    }

    private fun releaseWake() {
        wakeLock?.let { if (it.isHeld) it.release() }; wakeLock = null
        wifiLocks.forEach { if (it.isHeld) it.release() }; wifiLocks.clear()
        wifiCallback?.let { cb -> try { getSystemService(ConnectivityManager::class.java).apply { unregisterNetworkCallback(cb); bindProcessToNetwork(null) } } catch (_: Exception) {} }
        wifiCallback = null
    }

    /**
     * Swiping the app away ends the rig: stop the stream, close the 4K file, and only then stop the service (onDestroy
     * releases the camera, which must outlive the file's finalize). the Video Streamer server sees the phone go quiet and drops it.
     */
    override fun onTaskRemoved(rootIntent: Intent?) {
        super.onTaskRemoved(rootIntent)
        Log.i(TAG, "app closed: stopping (recording=${RigHub.recording.value})")
        uplink?.stop()                       // no reply may restart the recording while it closes
        stopStream()
        if (!RigHub.recording.value) { stopSelf(); return }
        recorder?.stop()
        val until = System.currentTimeMillis() + 5000
        main.post(object : Runnable {
            override fun run() {
                if (!RigHub.recording.value || System.currentTimeMillis() > until) stopSelf() else main.postDelayed(this, 100)
            }
        })
    }

    override fun onDestroy() {
        if (RigHub.service === this) RigHub.service = null
        tracker?.let { tracker = null; try { it.release() } catch (_: Exception) {} }
        uplink?.stop(); uplink = null; RigHub.uplink = null
        finder?.stop(); finder = null
        releaseWake()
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
        /** No built-in name: a phone finds the server by what it learned, by NSD, or by the address typed in Settings. */
        const val DEFAULT_SERVER = ""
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
