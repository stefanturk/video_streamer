package org.videostreamer.app.hub

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import org.videostreamer.app.HUB_PORT
import org.videostreamer.app.PrefsStore
import org.videostreamer.app.phoneId
import java.net.NetworkInterface

/** In-process meeting point between HubService and the control-room screen (like RigHub for the camera). */
object HubHolder {
    @Volatile private var hub: Hub? = null
    /** The one Hub of this app (the screen and the server share it). Its show state lives in prefs "vs_hub". */
    fun get(ctx: Context): Hub = synchronized(this) { hub ?: Hub(PrefsStore(ctx.applicationContext, "vs_hub")).also { hub = it } }
    /** Other phone control rooms seen on this network (names). Not empty = show the warning. */
    val otherRooms = MutableStateFlow<List<String>>(emptyList())
    /** Why the server is not listening (port taken), or null. */
    val serverProblem = MutableStateFlow<String?>(null)
    @Volatile var running = false
}

/**
 * The phone control room: runs [HubServer] on port 9200 in a foreground service, with the same CPU and Wi-Fi locks the camera
 * uses, while the role is Control room or Both. Registers `_videostreamer._tcp` so camera phones can find it, and watches for a
 * second control room.
 */
class HubService : Service() {
    private var server: HubServer? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private val wifiLocks = mutableListOf<WifiManager.WifiLock>()
    private var advertiser: NsdAdvertiser? = null
    private var finder: NsdFinder? = null
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var addrCache: Pair<Long, List<String>> = 0L to emptyList()

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) { stopSelf(); return START_NOT_STICKY }
        start()
        return START_STICKY
    }

    private fun start() {
        if (HubHolder.running) return
        HubHolder.running = true
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "video_streamer control room", NotificationManager.IMPORTANCE_LOW))
        val n = Notification.Builder(this, CHANNEL).setContentTitle("video_streamer control room on")
            .setContentText("Camera phones on this phone's hotspot report here").setSmallIcon(android.R.drawable.ic_menu_view).build()
        if (Build.VERSION.SDK_INT >= 34) startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE) else startForeground(NOTE_ID, n)
        acquireWake()
        val hub = HubHolder.get(this)
        hub.addresses = { addresses() }
        listen(hub)
        val id = phoneId(Build.MODEL, Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID) ?: "")
        advertiser = NsdAdvertiser(this, NSD_PREFIX + id, HUB_PORT).also { it.start() }
        finder = NsdFinder(this).also { it.start() }
        main.post(object : Runnable {
            override fun run() {
                val f = finder ?: return
                val others = otherControlRooms(f.names(), advertiser?.registeredName)
                if (others != HubHolder.otherRooms.value) { HubHolder.otherRooms.value = others; if (others.isNotEmpty()) Log.w(TAG, "another control room: $others") }
                main.postDelayed(this, 3000)
            }
        })
    }

    /** Listen on 9200; if the port is taken (a second copy, or a test server) say so and try again every 5 s. */
    private fun listen(hub: Hub) {
        if (!HubHolder.running) return
        try {
            server = HubServer(hub, HUB_PORT).also { it.start() }
            HubHolder.serverProblem.value = null
            Log.i(TAG, "control room listening on $HUB_PORT")
        } catch (e: Exception) {
            HubHolder.serverProblem.value = "Port $HUB_PORT is busy: phones cannot reach this control room yet"
            Log.w(TAG, "listen: ${e.message}")
            main.postDelayed({ listen(hub) }, 5000)
        }
    }

    /** This phone's private IPv4 addresses as base URLs (asked of the system at most every 10 s). */
    private fun addresses(): List<String> {
        val now = System.currentTimeMillis()
        addrCache.let { if (now - it.first < 10_000) return it.second }
        val ips = try {
            NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
                .flatMap { i -> i.inetAddresses.toList().filterIsInstance<java.net.Inet4Address>().map { it.hostAddress ?: "" } }
        } catch (e: Exception) { emptyList() }
        return hubAddresses(ips, HUB_PORT).also { addrCache = now to it }
    }

    private fun acquireWake() {
        if (wakeLock?.isHeld != true)
            wakeLock = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "videostreamer:hub").apply { acquire(12 * 3600_000L) }
        if (wifiLocks.isEmpty()) {
            val wm = applicationContext.getSystemService(WifiManager::class.java)
            @Suppress("DEPRECATION") val modes = listOf(WifiManager.WIFI_MODE_FULL_HIGH_PERF, WifiManager.WIFI_MODE_FULL_LOW_LATENCY)
            for (m in modes) try { wifiLocks += wm.createWifiLock(m, "videostreamer:hub$m").apply { setReferenceCounted(false); acquire() } }
                catch (e: Exception) { Log.w(TAG, "wifi lock $m: ${e.message}") }
        }
    }

    override fun onDestroy() {
        HubHolder.running = false
        main.removeCallbacksAndMessages(null)
        server?.stop(); server = null
        advertiser?.stop(); advertiser = null
        finder?.stop(); finder = null
        HubHolder.otherRooms.value = emptyList()
        wakeLock?.let { if (it.isHeld) it.release() }; wakeLock = null
        wifiLocks.forEach { if (it.isHeld) it.release() }; wifiLocks.clear()
        stopForeground(STOP_FOREGROUND_REMOVE)
        Log.i(TAG, "control room stopped")
        super.onDestroy()
    }

    companion object {
        const val TAG = "VSHub"
        const val CHANNEL = "hub"
        const val NOTE_ID = 2
        const val ACTION_START = "org.videostreamer.app.HUB_START"
        const val ACTION_STOP = "org.videostreamer.app.HUB_STOP"
        fun intent(ctx: Context, action: String) = Intent(ctx, HubService::class.java).setAction(action)
    }
}
