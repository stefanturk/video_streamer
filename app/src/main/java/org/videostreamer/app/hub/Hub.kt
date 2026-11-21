package org.videostreamer.app.hub

import org.json.JSONArray
import org.json.JSONObject
import org.videostreamer.app.KeyValueStore

/** One phone as the control-room screen and /state show it. */
data class TileView(
    val id: String, val name: String, val batteryPct: Int?, val charging: Boolean, val recording: Boolean, val recSeconds: Int?,
    val freeGb: Double?, val offline: Boolean, val ageS: Double, val snapshotAgeS: Double?, val snapshotMs: Long,
    val alerts: List<HubAlert>, val filesN: Int, val app: String?,
)

data class PhoneNeed(val id: String, val name: String, val need: HubNeed)

data class HubView(
    val tiles: List<TileView>, val show: Boolean, val showSinceMs: Long, val needs: List<PhoneNeed>,
    /** Names of phones heard before this session that have not called in yet: who to nudge. */
    val missing: List<String>, val connected: Int, val nowMs: Long,
) { val mode get() = if (show) "record" else "logo" }

/** Base URLs for every private IPv4 address this phone has (the hotspot's, a Wi-Fi's), on the hub's port: what the phones learn. */
fun hubAddresses(ips: List<String>, port: Int): List<String> {
    val private = Regex("""^(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)$""")
    return ips.filter { private.matches(it) }.distinct().map { "http://$it:$port" }
}

/**
 * The phone control room's memory: the last report of every camera phone (with when it came), its latest tile photo, a queue of
 * one-shot commands per phone, and the show (on = every phone records). Start and stop are one state, sent as `record` in every
 * reply, the same protocol as the Pi (vsapp/app.py). All methods are thread-safe; [poll] blocks until something changes.
 * The show and the phones it has heard of are kept in [store], so a restart mid-show never tells the phones to stop.
 */
class Hub(private val store: KeyValueStore? = null, private val clock: () -> Long = System::currentTimeMillis, val maxPhones: Int = MAX_PHONES) {
    private class Phone(var report: PhoneReport, var seenMs: Long) {
        var snap: ByteArray? = null; var snapMs = 0L
        val cmds = ArrayList<JSONObject>()
        var toldRecord: Boolean? = null; var toldEvery: Int? = null
        var leveled = false; var lastRecStartMs = Long.MIN_VALUE / 2
    }

    private val lock = Object()
    private val phones = LinkedHashMap<String, Phone>()
    /** Every phone heard of (this session or before), id -> name; and the ones from before this session. */
    private val known = LinkedHashMap<String, String>()
    private val knownBefore = LinkedHashMap<String, String>()
    private var viewerMs = Long.MIN_VALUE / 2
    /** What the phones are told: every address this hub answers on. Set by the service. */
    @Volatile var addresses: () -> List<String> = { emptyList() }

    var show: Boolean = store?.get(K_SHOW) == "1"
        private set
    var showSinceMs: Long = store?.get(K_SINCE)?.toLongOrNull() ?: 0L
        private set

    init {
        store?.get(K_KNOWN)?.split("\n")?.forEach { line ->
            val id = line.substringBefore('\t'); val name = line.substringAfter('\t', "")
            if (id.isNotEmpty()) known[id] = name.ifEmpty { id }
        }
        knownBefore.putAll(known)
    }

    private fun saveKnown() {
        while (known.size > MAX_KNOWN) known.remove(known.keys.first())
        store?.put(K_KNOWN, known.entries.joinToString("\n") { "${it.key}\t${it.value}" })
    }

    /** Start (true) or Stop (false) the show. Stop also queues rec_stop for apps too old to follow `record`. Wakes every long-poll. */
    fun setShow(on: Boolean) = synchronized(lock) {
        if (on == show) return@synchronized
        show = on
        showSinceMs = if (on) clock() else 0L
        store?.put(K_SHOW, if (on) "1" else "0"); store?.put(K_SINCE, showSinceMs.toString())
        for (p in phones.values) {
            if (on) p.leveled = false
            else queueLocked(p, JSONObject().put("cmd", "rec_stop"))
        }
        lock.notifyAll()
    }

    fun queue(id: String, cmd: JSONObject) = synchronized(lock) {
        phones[id]?.let { queueLocked(it, cmd); lock.notifyAll() }
    }

    private fun queueLocked(p: Phone, cmd: JSONObject) {
        p.cmds.add(cmd)
        while (p.cmds.size > MAX_QUEUED) p.cmds.removeAt(0)
    }

    private fun takeLocked(p: Phone): List<JSONObject> = ArrayList(p.cmds).also { p.cmds.clear() }

    /** Someone looks at the control room (this screen, or /state): tile photos every second for a while. */
    fun viewerSeen() = synchronized(lock) {
        val was = watched()
        viewerMs = clock()
        if (!was) lock.notifyAll()                       // the phones' long-polls answer now with the faster photo rate
    }

    private fun watched() = clock() - viewerMs <= VIEWER_MS
    fun snapshotEvery(): Int = synchronized(lock) { if (watched()) LIVE_PHOTO_S else PHOTO_S }

    /** A phone's status. Returns the reply (an ok=false "full" reply for a 17th phone). Throws IllegalArgumentException without an id. */
    fun report(j: JSONObject): JSONObject = synchronized(lock) { reportLocked(j).first }

    private fun reportLocked(j: JSONObject): Pair<JSONObject, Phone?> {
        val r = PhoneReport.parse(j)
        require(r.id.isNotEmpty()) { "id required" }
        val now = clock()
        var p = phones[r.id]
        if (p == null) {
            if (phones.size >= maxPhones)       // never tell a stranger to stop: no record field at all
                return JSONObject().put("ok", false).put("full", true).put("stream", false).put("snapshot_every", 60)
                    .put("commands", JSONArray()).put("featured", false).put("on_air", false) to null
            p = Phone(r, now); phones[r.id] = p
            val name = r.model ?: r.id
            if (known[r.id] != name) { known.remove(r.id); known[r.id] = name; saveKnown() }
        }
        p.report = r; p.seenMs = now
        val cmds = takeLocked(p).toMutableList()
        if (show && !p.leveled) { p.leveled = true; cmds += JSONObject().put("cmd", "level") }   // "this is level" as the show starts
        if (show && r.followsRecord != true && r.recording == false && now - p.lastRecStartMs >= REC_RETRY_MS) {
            p.lastRecStartMs = now; cmds += JSONObject().put("cmd", "rec_start")                  // an app too old to follow `record`
        }
        val reply = replyLocked(cmds)
        p.toldRecord = show; p.toldEvery = reply.getInt("snapshot_every")
        return reply to p
    }

    private fun replyLocked(cmds: List<JSONObject>): JSONObject = JSONObject()
        .put("ok", true).put("stream_to", JSONObject.NULL).put("stream", false).put("record", show).put("live", false)
        .put("snapshot_every", if (watched()) LIVE_PHOTO_S else PHOTO_S)
        .put("commands", JSONArray(cmds.take(MAX_QUEUED))).put("featured", false).put("on_air", false)
        .put("mode", if (show) "record" else "logo")
        .put("addresses", JSONArray(try { addresses() } catch (e: Exception) { emptyList<String>() }))
        .put("collect", JSONArray())

    /** Long-poll: like [report], but when nothing is new for this phone hold the answer until something is (Start, Stop, a command,
     *  a faster photo rate) or [waitMs] passes (capped at 25 s). */
    fun poll(j: JSONObject, waitMs: Long): JSONObject = synchronized(lock) {
        val id = PhoneReport.parse(j).id
        val before = phones[id]?.let { it.toldRecord to it.toldEvery }
        val (first, p) = reportLocked(j)
        if (p == null) return@synchronized first
        var reply = first
        val deadline = System.nanoTime() + waitMs.coerceIn(0, MAX_WAIT_MS) * 1_000_000
        fun same(r: JSONObject) = r.getJSONArray("commands").length() == 0 && before == (r.getBoolean("record") to r.getInt("snapshot_every"))
        while (same(reply)) {
            val left = (deadline - System.nanoTime()) / 1_000_000
            if (left <= 0) break
            lock.wait(left)
            if (phones[id] !== p) break                  // forgotten while waiting
            reply = replyLocked(takeLocked(p))
        }
        p.toldRecord = reply.getBoolean("record"); p.toldEvery = reply.getInt("snapshot_every")
        reply
    }

    /** Keep a phone's tile photo. Only for a phone the hub knows, or while there is room for it. */
    fun putSnapshot(id: String, jpeg: ByteArray): Boolean = synchronized(lock) {
        val p = phones[id] ?: return@synchronized false
        p.snap = jpeg; p.snapMs = clock(); true
    }

    fun snapshot(id: String): Pair<ByteArray, Long>? = synchronized(lock) { phones[id]?.let { p -> p.snap?.let { it to p.snapMs } } }

    /** Take an offline phone off the screen (a phone gone home). One that is calling in stays. */
    fun forget(id: String): Boolean = synchronized(lock) {
        val p = phones[id] ?: return@synchronized false
        if ((clock() - p.seenMs) / 1000.0 <= HubAlerts.OFFLINE_S) return@synchronized false
        phones.remove(id); known.remove(id); saveKnown(); lock.notifyAll(); true
    }

    /** Clear the "missing" list: forget every phone not seen this session. */
    fun forgetMissing() = synchronized(lock) {
        known.keys.retainAll(phones.keys); knownBefore.keys.retainAll(phones.keys); saveKnown()
    }

    fun view(): HubView = synchronized(lock) {
        val now = clock()
        val names = displayNames(phones.map { (id, p) -> id to (p.report.model ?: id) })
        val mode = if (show) "record" else "idle"
        val tiles = phones.map { (id, p) ->
            val r = p.report; val age = (now - p.seenMs) / 1000.0
            TileView(id, names[id] ?: id, r.batteryPct?.toInt(), r.charging == true, r.recording == true, r.recSeconds?.toInt(),
                r.freeGb, age > HubAlerts.OFFLINE_S, age, if (p.snap != null) (now - p.snapMs) / 1000.0 else null, p.snapMs,
                HubAlerts.alertsFor(r, age, false, mode), r.filesN, r.app)
        }
        val needs = phones.flatMap { (id, p) ->
            HubAlerts.needsFor(p.report, (now - p.seenMs) / 1000.0, null, p.report.filesN).map { PhoneNeed(id, names[id] ?: id, it) }
        }
        val missing = knownBefore.filterKeys { it !in phones }.values.toList()
        HubView(tiles, show, showSinceMs, needs, missing, tiles.count { !it.offline }, now)
    }

    /** GET /state: what an iPad or a browser needs to draw the tiles. Counts as someone watching. */
    fun stateJson(): JSONObject {
        viewerSeen()
        val v = view()
        fun alerts(a: List<HubAlert>) = JSONArray(a.map { JSONObject().put("kind", it.kind).put("level", it.level).put("text", it.text) })
        return JSONObject()
            .put("angles", JSONArray(v.tiles.map { t ->
                JSONObject().put("id", t.id).put("name", t.name).put("battery_pct", t.batteryPct ?: JSONObject.NULL).put("charging", t.charging)
                    .put("recording", t.recording).put("rec_seconds", t.recSeconds ?: JSONObject.NULL).put("free_gb", t.freeGb ?: JSONObject.NULL)
                    .put("offline", t.offline).put("age", t.ageS).put("snapshot_age", t.snapshotAgeS ?: JSONObject.NULL)
                    .put("alerts", alerts(t.alerts)).put("files_n", t.filesN).put("app", t.app ?: JSONObject.NULL)
            }))
            .put("needs", JSONArray(v.needs.map { n ->
                JSONObject().put("id", n.id).put("name", n.name).put("kind", n.need.kind).put("level", n.need.level).put("text", n.need.text)
            }))
            .put("missing", JSONArray(v.missing)).put("connected", v.connected)
            .put("show", v.show).put("mode", v.mode).put("server_time", v.nowMs / 1000.0)
    }

    companion object {
        const val MAX_PHONES = 16
        const val MAX_QUEUED = 20
        const val MAX_KNOWN = 32
        const val PHOTO_S = 30
        const val LIVE_PHOTO_S = 1
        const val VIEWER_MS = 6_000L
        const val MAX_WAIT_MS = 25_000L
        const val REC_RETRY_MS = 5_000L
        private const val K_SHOW = "hub|show"
        private const val K_SINCE = "hub|since"
        private const val K_KNOWN = "hub|known"

        /** Model names, with the end of the id added where two phones share a model ("Pixel 8a 1111"). */
        fun displayNames(phones: List<Pair<String, String>>): Map<String, String> {
            val dup = phones.groupingBy { it.second }.eachCount()
            return phones.associate { (id, name) ->
                id to if ((dup[name] ?: 0) > 1) "$name ${id.substringAfterLast('-').takeLast(4)}" else name
            }
        }
    }
}
