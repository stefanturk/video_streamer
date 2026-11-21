package org.videostreamer.app.hub

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs

/**
 * A camera phone's last status report, every field forced to its type: a wrong type becomes missing (null), never an exception
 * later. Anything on the hotspot can post here, so nothing is trusted. Port of vsapp/registry.py clean_report (the fields the
 * phone control room uses).
 */
data class PhoneReport(
    val id: String, val model: String? = null, val app: String? = null,
    val batteryPct: Double? = null, val charging: Boolean? = null, val minutesLeft: Double? = null, val chargeRate: Double? = null,
    val tempC: Double? = null, val thermal: Int = 0,
    val freeGb: Double? = null, val storageMinutesLeft: Double? = null,
    val wifiRssi: Double? = null, val tiltDeg: Double? = null,
    val recording: Boolean? = null, val recSeconds: Double? = null, val streaming: Boolean? = null, val streamOk: Boolean? = null,
    val error: String? = null, val guest: Boolean? = null, val followsRecord: Boolean? = null,
    /** How many of the phone's own 4K files it listed (only the count is shown at the venue). */
    val filesN: Int = 0,
) {
    companion object {
        const val MAX_FILES = 200

        private fun num(j: JSONObject, k: String): Double? {
            val v = j.opt(k)
            if (v !is Number) return null
            val d = v.toDouble()
            return if (d.isFinite()) d else null
        }
        private fun bool(j: JSONObject, k: String): Boolean? = j.opt(k) as? Boolean
        private fun str(j: JSONObject, k: String, max: Int = 80): String? {
            val v = j.opt(k)
            return if (v == null || v == JSONObject.NULL) null else v.toString().take(max)
        }
        private fun countFiles(v: Any?): Int {
            if (v !is JSONArray) return 0
            var n = 0
            for (i in 0 until v.length()) {
                val f = v.opt(i) as? JSONObject ?: continue
                val id = num(f, "id"); val size = num(f, "size"); val name = f.opt("name") as? String
                if (id == null || id < 0 || size == null || size < 0 || name.isNullOrEmpty()) continue
                val base = name.replace('\\', '/').substringAfterLast('/')
                if (base.isEmpty() || base == "." || base == "..") continue
                if (++n >= MAX_FILES) break
            }
            return n
        }

        fun parse(j: JSONObject): PhoneReport = PhoneReport(
            id = str(j, "id", 64) ?: "",
            model = str(j, "model"), app = str(j, "app"),
            batteryPct = num(j, "battery_pct"), charging = bool(j, "charging"), minutesLeft = num(j, "minutes_left"),
            chargeRate = num(j, "charge_rate"), tempC = num(j, "temp_c"), thermal = num(j, "thermal")?.toInt() ?: 0,
            freeGb = num(j, "free_gb"), storageMinutesLeft = num(j, "storage_minutes_left"),
            wifiRssi = num(j, "wifi_rssi"), tiltDeg = num(j, "tilt_deg"),
            recording = bool(j, "recording"), recSeconds = num(j, "rec_seconds"), streaming = bool(j, "streaming"), streamOk = bool(j, "stream_ok"),
            error = str(j, "error"), guest = bool(j, "guest"), followsRecord = bool(j, "follows_record"),
            filesN = if (bool(j, "guest") == true) 0 else countFiles(j.opt("files")),
        )
    }
}

/** Something worth the operator's attention about one phone. level: "warn" (amber) or "bad" (red). */
data class HubAlert(val kind: String, val level: String, val text: String)

/** Something that needs a person to lend a hand (plug it in, free space). action is "collect" only when there is somewhere to copy to. */
data class HubNeed(val kind: String, val level: String, val action: String?, val text: String)

/** Kotlin port of vsapp/registry.py alerts_for + needs_for: the same thresholds and the same words as the iPad control room. */
object HubAlerts {
    const val WARN_MIN = 30        // minutes of battery or storage left before a phone gets an amber alert
    const val BAD_MIN = 10         // ... and a red one under this
    const val OFFLINE_S = 15.0     // silent this long = not connected
    const val CHARGE_PCT = 30      // a phone under this that is not charging gets a "plug it in" reminder
    const val LOW_FREE_GB = 2.0    // storage is low under this many GB (or under WARN_MIN minutes of recording left)

    /** Python's str() of a number as the phone sends it: 80 not 80.0. */
    private fun n(d: Double): String = if (d == Math.floor(d) && abs(d) < 1e15) d.toLong().toString() else d.toString()
    /** Python's f"{x:.0f}" (round half to even). */
    private fun f0(d: Double): String = Math.rint(d).toLong().toString()

    private fun ago(age: Double) = if (age < 120) "last seen ${age.toLong()} s ago" else "last seen ${(age / 60).toLong()} min ago"

    fun alertsFor(r: PhoneReport, age: Double, wantStream: Boolean, phoneMode: String = "record"): List<HubAlert> {
        val out = mutableListOf<HubAlert>()
        fun add(kind: String, level: String, text: String) { out += HubAlert(kind, level, text) }
        if (age > OFFLINE_S) {
            // nothing current is known about a phone we cannot hear: say only that it is not connected and what fixes that
            add("contact", if (age > 45) "bad" else "warn", "not connected (${ago(age)}): open the app or fix its Wi-Fi")
            return out
        }
        val pct = r.batteryPct; val ml = r.minutesLeft
        if (pct != null && r.charging != true) {
            if (ml != null) {
                if (ml < WARN_MIN) add("battery", if (ml < BAD_MIN) "bad" else "warn", "battery ${n(pct)}% · ~${ml.toLong()} min left")
            } else if (pct < 20) add("battery", if (pct < 10) "bad" else "warn", "battery ${n(pct)}%")
        } else if (pct != null && r.charging == true && (r.chargeRate ?: 0.0) < -1.0 && pct < 100) {
            add("battery", if (pct < 10) "bad" else "warn", "charging but still draining (${n(pct)}%): use a stronger charger")
        }
        val th = r.thermal; val temp = r.tempC
        val hint = if (r.charging == true) ": move it off the charger" else ""
        when {
            th >= 4 -> add("heat", "bad", "too hot: recording stops to protect the phone$hint")
            th >= 3 -> add("heat", "bad", "overheating: stream paused (still recording)$hint")
            th >= 2 || (temp != null && temp >= 40) -> add("heat", "warn", (if (temp != null) "hot (${f0(temp)} C)" else "hot") + hint)
        }
        val free = r.freeGb; val sm = r.storageMinutesLeft
        val gb = if (free != null) " (${f0(free)} GB)" else ""
        if (sm != null && sm < WARN_MIN) add("storage", if (sm < BAD_MIN) "bad" else "warn", "storage full in ~${sm.toLong()} min$gb")
        else if (free != null && free < 2) add("storage", "bad", "storage almost full$gb")
        r.wifiRssi?.let { if (it < -75) add("wifi", "warn", "weak Wi-Fi (${n(it)} dBm)") }
        r.tiltDeg?.let { t ->
            if (abs(t) > 25) {
                if (r.guest == true) add("tipped", "warn", "not being held? (phone put down or in a pocket, ${f0(abs(t))} deg off level)")
                else add("tipped", "bad", "tipped over? (${f0(abs(t))} deg off)")
            }
        }
        var err = r.error?.takeIf { it.isNotEmpty() }
        if (phoneMode != "idle" && phoneMode != "stream" && r.recording == false) {
            add("recording", if (err != null) "bad" else "warn", if (err != null) "not recording: $err" else "not recording")
            err = null                                       // the reason is already on the line above
        }
        if (wantStream && (r.streaming == false || r.streamOk == false)) add("stream", "warn", "stream is down")
        if (err != null && out.none { err.lowercase().contains(it.kind) }) add("error", "warn", err)
        return out
    }

    /** What needs a person for one phone: plug a low battery in; free space or copy files off when storage runs low.
     *  copyTo names a ready destination (null = none, as at a venue); todo = how many of its files are not copied yet. */
    fun needsFor(r: PhoneReport, age: Double, copyTo: String?, todo: Int): List<HubNeed> {
        if (age > OFFLINE_S) return emptyList()
        val out = mutableListOf<HubNeed>()
        val pct = r.batteryPct
        if (pct != null && r.charging != true && pct < CHARGE_PCT)
            out += HubNeed("charge", if (pct < 10) "bad" else "warn", null, "battery ${n(pct)}%: plug it in before the next show")
        val free = r.freeGb; val sm = r.storageMinutesLeft
        if ((sm != null && sm < WARN_MIN) || (free != null && free < LOW_FREE_GB)) {
            val gb = if (free != null) " (${f0(free)} GB left)" else ""
            val files = "$todo file${if (todo != 1) "s" else ""}"
            out += when {
                todo > 0 && copyTo != null -> HubNeed("storage", "warn", "collect", "low on storage$gb. Copy its $files to $copyTo now?")
                todo > 0 -> HubNeed("storage", "warn", null, "low on storage$gb, and no destination is ready to copy its $files to")
                else -> HubNeed("storage", "warn", null, "low on storage$gb: free some space on the phone")
            }
        }
        return out
    }
}
