package org.videostreamer.app

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.acos
import kotlin.math.sqrt

/** The phone's status as sent to the Video Streamer server every few seconds. Unknown values are null (never a made-up zero). */
data class StatusReport(
    val id: String, val model: String, val app: String,
    val batteryPct: Int, val charging: Boolean, val minutesLeft: Int?,
    val tempC: Double?, val thermal: Int, val freeGb: Double, val storageMinutesLeft: Int,
    val wifiRssi: Int?, val wifiMbps: Int?,
    val recording: Boolean, val recSeconds: Int, val streaming: Boolean, val streamOk: Boolean, val zoom: Float,
    val tiltDeg: Int?, val orientation: String, val error: String?,
    val streamSize: String? = null,
    /** The camera's zoom range, so the iPad offers only the lens steps this phone has. null until the camera is bound. */
    val zoomMin: Float? = null, val zoomMax: Float? = null,
    /** The Feature me button: "put me on air until I let go". */
    val feature: Boolean = false,
    /** While on the charger: % per hour the battery is really gaining (negative = still draining). null = not charging / no history yet. */
    val chargeRate: Double? = null,
    /** Our 4K files (newest 200) and what is uploading now. */
    val files: List<FileInfo> = emptyList(), val uploads: List<UploadInfo> = emptyList(),
    /** The phone's whole storage in GB (so the Pi can clear by % free) and whether it records the mic (null = unknown). */
    val totalGb: Double? = null, val mic: Boolean? = null,
    /** How long this phone holds each frame (ms, median of the last ~3 s): camera to encoded, and camera to the network. null = unknown
     *  or not streaming. encMode: whether the encoder took the low-latency settings ("low-latency" / "default"). */
    val encMs: Int? = null, val sendMs: Int? = null, val encMode: String? = null,
) {
    fun toJson(): String = JSONObject().apply {
        put("id", id); put("model", model); put("app", app)
        put("battery_pct", batteryPct); put("charging", charging); put("minutes_left", minutesLeft ?: JSONObject.NULL)
        put("temp_c", tempC ?: JSONObject.NULL); put("thermal", thermal)
        put("total_gb", totalGb ?: JSONObject.NULL); put("mic", mic ?: JSONObject.NULL)
        put("free_gb", freeGb); put("storage_minutes_left", storageMinutesLeft)
        put("wifi_rssi", wifiRssi ?: JSONObject.NULL); put("wifi_mbps", wifiMbps ?: JSONObject.NULL)
        put("recording", recording); put("rec_seconds", recSeconds); put("streaming", streaming); put("stream_ok", streamOk)
        put("zoom", zoom.toDouble()); put("tilt_deg", tiltDeg ?: JSONObject.NULL); put("orientation", orientation)
        put("error", error ?: JSONObject.NULL); put("stream_size", streamSize ?: JSONObject.NULL)
        put("zoom_min", zoomMin?.toDouble() ?: JSONObject.NULL); put("zoom_max", zoomMax?.toDouble() ?: JSONObject.NULL)
        put("follows_record", true); put("tracker", true); put("feature", feature); put("charge_rate", chargeRate ?: JSONObject.NULL)
        put("enc_ms", encMs ?: JSONObject.NULL); put("send_ms", sendMs ?: JSONObject.NULL); put("enc_mode", encMode ?: JSONObject.NULL)
        put("files", JSONArray(files.map { f -> JSONObject().apply {
            put("id", f.id); put("name", f.name); put("size", f.size); put("t", f.t); if (f.sha != null) put("sha", f.sha); if (f.pending) put("pending", true) } }))
        put("uploads", JSONArray(uploads.map { u -> JSONObject().apply {
            put("id", u.id); put("name", u.name); put("sent", u.sent); put("size", u.size); put("state", u.state) } }))
    }.toString()
}

data class UplinkCommand(val cmd: String, val value: Double? = null, val seconds: Int? = null,
                         /** crop: zoom centre (0-1 of the picture), zoom factor, and how long to ease there. */
                         val x: Double? = null, val y: Double? = null, val scale: Double? = null, val rampS: Double? = null,
                         /** delete: which file (strings, like every one-shot field): MediaStore id, name, size, and "1" when the iPad forced it. */
                         val id: String? = null, val name: String? = null, val size: String? = null, val force: String? = null)

data class UplinkReply(
    val streamTo: String?, val stream: Boolean, val snapshotEvery: Int, val commands: List<UplinkCommand>,
    /** "1080p" or "720p": what the Video Streamer server wants; applied the next time the camera starts (never mid-recording). null = keep ours. */
    val size: String? = null,
    /** SRT latency; the larger of both ends wins, so the phone must not ask for more than the LAN needs. */
    val srtLatencyMs: Int = DEFAULT_SRT_LATENCY_MS,
    /** The Pi's wish as a state: true = be recording, false = don't. null = no opinion (old server): change nothing. */
    val record: Boolean? = null,
    /** The Pi features us (on air until we let go or the iPad taps another camera). null = old server. */
    val featured: Boolean? = null,
    /** This camera is on the TVs right now, whoever put it there (Auto, Smart, an iPad tap, Feature me). null = old server. */
    val onAir: Boolean? = null,
    /** The files the Pi wants uploaded now, as state (one at a time). null = old server: do nothing. */
    val collect: List<CollectItem>? = null,
    /** The rig is streaming (Streaming or Recording mode). null = old server. Feature me follows this, not the record wish. */
    val live: Boolean? = null,
    /** Every address the Pi answers on (one per network it is on, plus its names), as base URLs. null = old server. Kept, so the phone can find the Pi on either network. */
    val addresses: List<String>? = null,
    /** "Keep out of the Stream": record the 4K file only, leave the live 1080p path out of the camera (some phones drop 4K frames with both). null = old server. */
    val recordOnly: Boolean? = null,
    /** 0.32+: whom the on-device tracker should follow (the control room's tags). null = none asked (an older server, or the Follow switch is off): no tracker runs. */
    val trackInit: List<org.videostreamer.app.tracker.TrackInit>? = null,
)

const val FEATURE_GRACE_MS = 3_000L

/** The Feature me button shows what the Pi says, except just after a press (the Pi may not have heard yet). An iPad tap on
 *  another camera, or no show running, turns it back off. */
fun featureAfterReply(want: Boolean, featured: Boolean?, nowMs: Long, pressedAtMs: Long): Boolean =
    if (featured == null || nowMs - pressedAtMs < FEATURE_GRACE_MS) want else featured

/** May the Feature me button be pressed? Only with the control room reachable and a show on (a press would go nowhere). Once featured it
 *  can always be let go. showOn = the Pi's record wish (it follows the show); null = an old server, so leave the button alone. */
fun featureAvailable(connected: Boolean, showOn: Boolean?, featured: Boolean, live: Boolean? = null): Boolean =
    featured || (connected && (live ?: showOn) != false)

const val DEFAULT_SRT_LATENCY_MS = 200
const val POLL_WAIT_S = 4

fun parseTrackInit(o: JSONObject?): org.videostreamer.app.tracker.TrackInit? {
    if (o == null) return null
    val id = o.optString("id").ifEmpty { return null }
    if (!o.has("x") || !o.has("y")) return null
    val x = o.optDouble("x", Double.NaN); val y = o.optDouble("y", Double.NaN)
    if (x.isNaN() || y.isNaN() || x < 0.0 || x > 1.0 || y < 0.0 || y > 1.0) return null
    return org.videostreamer.app.tracker.TrackInit(id, x.toFloat(), y.toFloat())
}

/** The tracker's positions as the body of POST /api/phone/track. */
fun trackBody(id: String, fixes: List<org.videostreamer.app.tracker.TrackFix>): ByteArray = JSONObject().apply {
    put("id", id)
    put("track", JSONArray(fixes.map { f -> JSONObject().apply { put("id", f.id); put("x", f.x.toDouble()); put("conf", f.conf.toDouble()) } }))
}.toString().toByteArray()

fun parseReply(body: String): UplinkReply? = try {
    val j = JSONObject(body)
    val cmds = j.optJSONArray("commands") ?: JSONArray()
    UplinkReply(
        streamTo = if (j.isNull("stream_to")) null else j.optString("stream_to").ifEmpty { null },
        stream = j.optBoolean("stream", false),
        snapshotEvery = j.optInt("snapshot_every", 60),
        commands = (0 until cmds.length()).mapNotNull { i ->
            cmds.optJSONObject(i)?.let { c ->
                fun d(k: String) = if (c.has(k) && !c.isNull(k)) c.optDouble(k) else null
                UplinkCommand(c.optString("cmd"), d("value"), if (c.has("seconds")) c.optInt("seconds") else null,
                    d("x"), d("y"), d("scale"), d("ramp_s"), c.optString("id").ifEmpty { null }, c.optString("name").ifEmpty { null },
                    c.optString("size").ifEmpty { null }, c.optString("force").ifEmpty { null })
            }
        },
        size = if (j.isNull("size")) null else j.optString("size").ifEmpty { null },
        srtLatencyMs = j.optInt("srt_latency_ms", DEFAULT_SRT_LATENCY_MS).coerceIn(60, 2000),
        record = if (j.has("record") && !j.isNull("record")) j.optBoolean("record") else null,
        featured = if (j.has("featured") && !j.isNull("featured")) j.optBoolean("featured") else null,
        live = if (j.has("live") && !j.isNull("live")) j.optBoolean("live") else null,
        onAir = if (j.has("on_air") && !j.isNull("on_air")) j.optBoolean("on_air") else null,
        collect = j.optJSONArray("collect")?.let { arr -> (0 until arr.length()).mapNotNull { parseCollectItem(arr.optJSONObject(it)) } },
        addresses = j.optJSONArray("addresses")?.let { arr -> (0 until arr.length()).map { arr.optString(it).trim() }.filter { it.isNotEmpty() } },
        recordOnly = if (j.has("record_only") && !j.isNull("record_only")) j.optBoolean("record_only") else null,
        trackInit = j.optJSONArray("track_init")?.let { arr -> (0 until arr.length()).mapNotNull { parseTrackInit(arr.optJSONObject(it)) } },
    )
} catch (e: Exception) { null }

fun pollPath(waitS: Int) = "/api/phone/poll?wait=$waitS"

/** Encoder bitrate for the live stream: 3 Mbps at 720p, 6 Mbps at 1080p (only one phone streams at a time). */
fun streamBitrate(w: Int, h: Int): Int = if (w.toLong() * h >= 1920L * 1080) 6_000_000 else 3_000_000

/** Preview (= stream source) size to ask CameraX for. 1080p unless the Video Streamer server asked for 720p. */
fun previewTarget(size: String?): Pair<Int, Int> = if (size == "720p") 1280 to 720 else 1920 to 1080

/** Reconnect quickly first (an on-demand start must not wait 5 s for a listener that was restarting), then back off. */
fun retryDelayMs(attempt: Int, maxMs: Long): Long = minOf(maxMs, 300L shl attempt.coerceIn(0, 20))

sealed class StreamAction {
    object None : StreamAction()
    object Stop : StreamAction()
    data class Start(val dest: String) : StreamAction()
}

/**
 * Follow the server's wish about the stream, with two safeties: a stream the person stopped by hand stays stopped
 * (`suppressed`), and nothing happens without a camera. The 4K recording is never touched here.
 */
fun streamAction(want: Boolean, streamTo: String?, sending: Boolean, lastDest: String?, cameraOn: Boolean): StreamAction = when {
    !cameraOn -> StreamAction.None
    want && streamTo != null && (!sending || lastDest != streamTo) -> StreamAction.Start(streamTo)
    !want && sending -> StreamAction.Stop
    else -> StreamAction.None
}

/** Time left from the recent drain rate (last 30 min of samples). Charging clears the history. */
class BatteryTrend {
    private val samples = ArrayDeque<Pair<Long, Int>>()
    private val chargeSamples = ArrayDeque<Pair<Long, Int>>()
    fun add(nowMs: Long, pct: Int, charging: Boolean) {
        if (charging) {
            samples.clear()
            chargeSamples.addLast(nowMs to pct)
            while (chargeSamples.isNotEmpty() && nowMs - chargeSamples.first().first > WINDOW_MS) chargeSamples.removeFirst()
            return
        }
        chargeSamples.clear()
        samples.addLast(nowMs to pct)
        while (samples.isNotEmpty() && nowMs - samples.first().first > WINDOW_MS) samples.removeFirst()
    }
    /** % per hour over the recent charging history (needs 5 minutes of it). Negative = the camera drains faster than the charger fills. */
    fun chargeRatePerHour(): Double? {
        if (chargeSamples.size < 2) return null
        val (t0, p0) = chargeSamples.first(); val (t1, p1) = chargeSamples.last()
        val minutes = (t1 - t0) / 60_000.0
        if (minutes < 5) return null
        return (p1 - p0) / (minutes / 60.0)
    }
    fun minutesLeft(pct: Int): Int? {
        if (samples.size < 2) return null
        val (t0, p0) = samples.first(); val (t1, p1) = samples.last()
        val minutes = (t1 - t0) / 60_000.0
        val drop = p0 - p1
        if (minutes < 3 || drop < 1) return null
        return (pct / (drop / minutes)).toInt()
    }
    companion object { const val WINDOW_MS = 30 * 60_000L }
}

const val REC_BYTES_PER_SEC = 6_500_000L   // ~50 Mbps 4K plus margin

fun storageMinutesLeft(freeBytes: Long): Int = (freeBytes / REC_BYTES_PER_SEC / 60).toInt().coerceAtLeast(0)

/** Angle between the gravity vector when the phone was set up and now. Null if a sensor reading is unusable. */
fun tiltDegrees(ref: FloatArray?, cur: FloatArray): Float? {
    if (ref == null) return null
    val a = sqrt(ref[0] * ref[0] + ref[1] * ref[1] + ref[2] * ref[2]); val b = sqrt(cur[0] * cur[0] + cur[1] * cur[1] + cur[2] * cur[2])
    if (a < 1f || b < 1f) return null
    val cos = ((ref[0] * cur[0] + ref[1] * cur[1] + ref[2] * cur[2]) / (a * b)).coerceIn(-1f, 1f)
    return Math.toDegrees(acos(cos).toDouble()).toFloat()
}

/** Stable id from the model plus a few characters of the Android id, safe in URLs: "pixel-8a-3f9c". */
fun phoneId(model: String, androidId: String): String {
    val slug = model.trim().lowercase().replace(Regex("[^a-z0-9]+"), "-").trim('-')
    val suffix = androidId.lowercase().filter { it.isLetterOrDigit() }.take(4).padEnd(4, '0')
    return "$slug-$suffix"
}

enum class RecordAction { None, Start, Stop }

const val REC_RETRY_MS = 5_000L

/**
 * Record when the Pi says record. Only an explicit false stops: losing the Pi (no reply, or an old server: null) never stops a
 * recording. A start that did not take (storage, heat, camera) is retried at most every 5 s. Without a camera yet, the start
 * is queued by the service until it is bound.
 */
fun recordAction(want: Boolean?, recording: Boolean, cameraOn: Boolean, nowMs: Long, lastStartMs: Long): RecordAction = when {
    want == true && !recording && nowMs - lastStartMs >= REC_RETRY_MS -> RecordAction.Start
    want == false && recording -> RecordAction.Stop
    else -> RecordAction.None
}

/** What the phone is doing, in one or two lines. Nothing about the Video Streamer server while it is there; its absence is the red warning card. */
fun phoneStatus(recording: Boolean, recSeconds: Long, connected: Boolean, everConnected: Boolean, notice: String?, live: Boolean? = null): String {
    val streaming = connected && live == true && !recording
    val first = when {
        recording -> "● RECORDING  %d:%02d".format(recSeconds / 60, recSeconds % 60)
        notice != null -> "Not recording: $notice"
        streaming -> "● STREAMING"
        else -> "Off air"
    }
    return when {
        recording && notice != null -> "$first\n$notice"
        streaming && notice == null -> "$first\nnot recording"
        !recording && notice == null && connected -> "$first\nWaiting for the show"
        else -> first
    }
}

/** This phone's Wi-Fi right now. [gateway] is the router's address as WifiManager gives it (0 = none); [ssid] is null when the OS hides it (no location permission). */
data class WifiNow(val onWifi: Boolean, val gateway: Int, val ssid: String?)

/** The Wi-Fi this phone was on the last time the control room answered. */
data class WifiGood(val gateway: Int, val ssid: String?)

/** The OS writes "<unknown ssid>" when it will not say, and wraps real names in quotes. */
fun cleanSsid(raw: String?): String? {
    val s = raw?.trim()?.removeSurrounding("\"") ?: return null
    return s.takeIf { it.isNotEmpty() && !it.startsWith("<unknown") }
}

/** Why the Pi cannot be reached, in words a person can act on. Networks are told apart by the router's address (the name is often hidden by the OS).
 *  null = the Wi-Fi facts are not known, so no reason is given. */
fun wifiReason(now: WifiNow?, good: WifiGood?): String? {
    if (now == null) return null
    val goodName = good?.ssid?.let { "\"$it\"" }
    if (!now.onWifi) return "This phone is not on Wi-Fi. Join " + (goodName ?: "the show's Wi-Fi")
    if (good != null && now.gateway != 0 && good.gateway != 0 && now.gateway != good.gateway)
        return (if (now.ssid != null) "Wrong Wi-Fi: this phone is on \"${now.ssid}\". " else "Wrong Wi-Fi. ") + "Join " + (goodName ?: "the Wi-Fi the Pi is on")
    return "On Wi-Fi" + (now.ssid?.let { " \"$it\"" } ?: "") + ", but the Pi is not answering. Check the Pi and the router are on"
}

/** The urgent card shown only when the Video Streamer server cannot be reached (null = fine, show nothing). With Wi-Fi facts, the second line says why. */
fun controlRoomWarning(connected: Boolean, everConnected: Boolean, recording: Boolean, wifi: WifiNow? = null, good: WifiGood? = null): String? {
    if (connected) return null
    val head = if (!everConnected) "NO CONTROL ROOM" else "LOST THE CONTROL ROOM"
    val why = wifiReason(wifi, good)
    return when {
        why != null -> head + "\n" + (if (everConnected && recording) "Still recording. " else "") + why
        !everConnected -> "NO CONTROL ROOM\nCan't reach the Pi. Check this phone's Wi-Fi"
        recording -> "LOST THE CONTROL ROOM\nStill recording. Check this phone's Wi-Fi"
        else -> "LOST THE CONTROL ROOM\nCheck this phone's Wi-Fi"
    }
}

const val MAX_SERVERS = 8

private val PRIVATE_V4 = Regex("""^(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)$""")

/** A host a learned address may use: a private network address, or a name that only exists on a local network. The Pi is trusted to teach us where
 *  it lives, but never a public address (a venue's router could be sitting there). */
fun isLocalHost(host: String?): Boolean =
    host != null && (PRIVATE_V4.matches(host) || host.endsWith(".lan") || host.endsWith(".local"))

/** A base URL we can try. What was typed gets http:// put in front when it has no scheme; what the Pi taught us must also be a local host. */
private fun cleanServer(s: String?, learned: Boolean = false): String? {
    var t = s?.trim()?.trimEnd('/') ?: return null
    if (t.isEmpty() || t.contains(' ')) return null
    if (!learned && !t.contains("://")) t = "http://$t"
    if (!(t.startsWith("http://") || t.startsWith("https://"))) return null
    if (learned && !isLocalHost(try { java.net.URI(t).host } catch (e: Exception) { null })) return null
    return t
}

/** The addresses to try for the control room, in order: the one that worked last, the one typed in Settings (or the default), then the control rooms
 *  found on this network (a phone control room by NSD, the Wi-Fi's gateway = the hotspot phone), then every address the Pi has told us. Found ones
 *  must be local like learned ones. No repeats, at most MAX_SERVERS. */
fun candidateServers(typed: String, lastGood: String?, learned: List<String>, discovered: List<String> = emptyList()): List<String> =
    (listOf(cleanServer(lastGood), cleanServer(typed)) + discovered.map { cleanServer(it, learned = true) } + learned.map { cleanServer(it, learned = true) })
        .filterNotNull().distinct().take(MAX_SERVERS)

/** The port a phone control room listens on (the Pi's own web port too). */
const val HUB_PORT = 9200

/** The Wi-Fi gateway as a control-room address. On a phone hotspot the gateway is the hotspot phone itself. Android reports the IPv4
 *  address as a little-endian int (first byte lowest); 0 = not on Wi-Fi. Only a private address is used. */
fun candidateGatewayUrl(gatewayInt: Int): String? {
    if (gatewayInt == 0) return null
    val ip = (0 until 4).joinToString(".") { ((gatewayInt ushr (8 * it)) and 0xff).toString() }
    return if (isLocalHost(ip)) "http://$ip:$HUB_PORT" else null
}

/** A control room found by NSD (host address + port) as a base URL, if it is on a local network. */
fun nsdUrl(host: String?, port: Int): String? = if (host != null && port in 1..65535 && isLocalHost(host)) "http://$host:$port" else null

/** What the phone remembers of the Pi's addresses: what the Pi says now replaces the old list (a network it has left stops being tried); an old
 *  server, or a Pi that names no address at all, changes nothing. */
fun mergeLearned(old: List<String>, fresh: List<String>?): List<String> {
    val clean = fresh?.mapNotNull { cleanServer(it, learned = true) }?.distinct()?.take(MAX_SERVERS)
    return if (clean.isNullOrEmpty()) old else clean
}

/** One request to one address: what the server answered. */
class PostResult(val code: Int, val body: ByteArray?)

/** Try the addresses in order. null from [attempt] = could not connect, so go on to the next. Anything a server answered (even an HTTP error, or a
 *  failure after the request was sent, code -1) ends the round: the request is never sent again to another address. Only a 2xx makes an address "the one that works". */
fun tryInOrder(candidates: List<String>, attempt: (String) -> PostResult?, onGood: (String) -> Unit): PostResult? {
    for (base in candidates) {
        val r = attempt(base) ?: continue
        if (r.code in 200..299) onGood(base)
        return r
    }
    return null
}

/** The control room's address book: tries what worked last, then what was typed, then what the Pi taught us, and survives restarts (the store). */
class ServerBook(private val typed: () -> String, private val store: KeyValueStore,
                 /** Control rooms found on this network now (NSD, the Wi-Fi gateway). Asked each round. */
                 private val discovered: () -> List<String> = { emptyList() },
                 /** Set when this phone is its own control room (role Both): talk to that only. */
                 private val pinned: () -> String? = { null }) {
    private fun learned() = store.get("srv|addrs").orEmpty().split("\n").filter { it.isNotBlank() }
    /** The last address that answered, unless the typed address has been changed since (a new Settings entry wins). */
    private fun lastGood(): String? = store.get("srv|good")?.takeIf { it.isNotBlank() && store.get("srv|typed") == typed() }

    fun candidates(): List<String> = pinned()?.let { listOf(it) }
        ?: candidateServers(typed(), lastGood(), learned(), try { discovered() } catch (e: Exception) { emptyList() })
    fun worked(base: String) { store.put("srv|good", base); store.put("srv|typed", typed()) }
    fun learn(fresh: List<String>?) {
        val merged = mergeLearned(learned(), fresh).joinToString("\n")
        if (merged != store.get("srv|addrs").orEmpty()) store.put("srv|addrs", merged)
    }
    /** The phone moved to another Wi-Fi: forget which address worked, try the preferred one first again. What it learned stays. */
    fun networkChanged() { store.put("srv|good", "") }
}

/** A big "plug me in" message for a phone that is running down off the charger (null = nothing to say). */
fun batteryNudge(pct: Int, charging: Boolean): String? = when {
    charging || pct > 20 -> null
    pct <= 10 -> "PLUG ME IN NOW\nBattery $pct%"
    else -> "PLUG ME IN\nBattery $pct%"
}

/** A "copy files off" message for a phone running out of room (null = plenty). Same thresholds as the control room: under 30 minutes of recording, or under 2 GB. */
fun storageNudge(freeGb: Double, minutesLeft: Int): String? = when {
    minutesLeft < 10 -> "STORAGE ALMOST FULL\n$minutesLeft min of recording left. Copy files off"
    minutesLeft < 30 -> "LOW ON STORAGE\n$minutesLeft min of recording left. Copy files off"
    freeGb < 2.0 -> "LOW ON STORAGE\n${"%.1f".format(freeGb)} GB left. Copy files off"
    else -> null
}

/** Window brightness: nearly black when the phone has sat still (saves battery and heat on a phone on a stand), unless something needs a person to read it. -1 = the system's own level. */
fun screenBrightnessFor(still: Boolean, needsAttention: Boolean): Float = if (still && !needsAttention) 0.01f else -1f
