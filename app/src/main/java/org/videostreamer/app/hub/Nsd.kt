package org.videostreamer.app.hub

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.util.Log
import org.videostreamer.app.nsdUrl
import java.util.concurrent.ConcurrentHashMap

/**
 * Finds phone control rooms on the local network. Behind an interface so the address order (ServerBook) stays pure and tested;
 * the real one is [NsdFinder]. NSD on a hotspot needs a real-device test: some phones do not pass multicast on their hotspot,
 * which is why the Wi-Fi gateway is tried as well.
 */
interface ControlRoomFinder {
    fun start()
    fun stop()
    /** Base URLs of the control rooms found and resolved, e.g. http://192.168.43.1:9200. */
    fun found(): List<String>
    /** The service names seen (resolved or not), to spot a second control room. */
    fun names(): Set<String>
}

/** Browses for `_videostreamer._tcp` with NsdManager and resolves each one (one at a time: older Android allows no more). */
class NsdFinder(ctx: Context) : ControlRoomFinder {
    private val nsd = ctx.applicationContext.getSystemService(NsdManager::class.java)
    private val urls = ConcurrentHashMap<String, String>()
    private val seen = ConcurrentHashMap.newKeySet<String>()
    private val queue = ArrayDeque<NsdServiceInfo>()
    private var resolving = false
    private var listener: NsdManager.DiscoveryListener? = null

    override fun start() {
        if (listener != null || nsd == null) return
        val l = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(type: String) { Log.i(TAG, "looking for control rooms") }
            override fun onDiscoveryStopped(type: String) {}
            override fun onStartDiscoveryFailed(type: String, code: Int) { Log.w(TAG, "discovery failed $code"); listener = null }
            override fun onStopDiscoveryFailed(type: String, code: Int) {}
            override fun onServiceFound(info: NsdServiceInfo) {
                val name = info.serviceName ?: return
                if (!name.startsWith(NSD_PREFIX)) return
                seen.add(name)
                synchronized(queue) { queue.addLast(info) }
                next()
            }
            override fun onServiceLost(info: NsdServiceInfo) {
                info.serviceName?.let { seen.remove(it); urls.remove(it) }
            }
        }
        try { nsd.discoverServices(NSD_TYPE, NsdManager.PROTOCOL_DNS_SD, l); listener = l } catch (e: Exception) { Log.w(TAG, "discovery: ${e.message}") }
    }

    private fun next() {
        val info = synchronized(queue) { if (resolving || queue.isEmpty()) return; resolving = true; queue.removeFirst() }
        @Suppress("DEPRECATION")
        try {
            nsd.resolveService(info, object : NsdManager.ResolveListener {
                override fun onServiceResolved(si: NsdServiceInfo) {
                    nsdUrl(si.host?.hostAddress, si.port)?.let { urls[si.serviceName] = it; Log.i(TAG, "control room ${si.serviceName} at $it") }
                    done()
                }
                override fun onResolveFailed(si: NsdServiceInfo, code: Int) { Log.d(TAG, "resolve ${si.serviceName}: $code"); done() }
            })
        } catch (e: Exception) { Log.w(TAG, "resolve: ${e.message}"); done() }
    }

    private fun done() { synchronized(queue) { resolving = false }; next() }

    override fun stop() {
        listener?.let { try { nsd.stopServiceDiscovery(it) } catch (_: Exception) {} }
        listener = null; urls.clear(); seen.clear()
    }

    override fun found(): List<String> = urls.values.toList().sorted()
    override fun names(): Set<String> = seen.toSet()

    companion object { const val TAG = "VSNsd" }
}

/** The control room's own NSD record, so camera phones can find it on any network. */
class NsdAdvertiser(ctx: Context, private val wantName: String, private val port: Int) {
    private val nsd = ctx.applicationContext.getSystemService(NsdManager::class.java)
    private var listener: NsdManager.RegistrationListener? = null
    /** The name it really got (NSD renames on a clash); null until registered. */
    @Volatile var registeredName: String? = null
        private set

    fun start() {
        if (listener != null || nsd == null) return
        val info = NsdServiceInfo().apply { serviceName = wantName; serviceType = NSD_TYPE; port = this@NsdAdvertiser.port }
        val l = object : NsdManager.RegistrationListener {
            override fun onServiceRegistered(si: NsdServiceInfo) { registeredName = si.serviceName; Log.i(NsdFinder.TAG, "registered ${si.serviceName}") }
            override fun onRegistrationFailed(si: NsdServiceInfo, code: Int) { Log.w(NsdFinder.TAG, "register failed $code"); listener = null }
            override fun onServiceUnregistered(si: NsdServiceInfo) {}
            override fun onUnregistrationFailed(si: NsdServiceInfo, code: Int) {}
        }
        try { nsd.registerService(info, NsdManager.PROTOCOL_DNS_SD, l); listener = l } catch (e: Exception) { Log.w(NsdFinder.TAG, "register: ${e.message}") }
    }

    fun stop() {
        listener?.let { try { nsd.unregisterService(it) } catch (_: Exception) {} }
        listener = null; registeredName = null
    }
}
