package org.videostreamer.app.hub

/** What this phone does at a show. Kept in prefs ("role"); CAMERA is how every phone worked before 0.27. */
enum class Role(val films: Boolean, val hosts: Boolean, val label: String) {
    CAMERA(true, false, "Camera: films, and takes orders from the control room"),
    CONTROL_ROOM(false, true, "Control room: runs the show, does not film"),
    BOTH(true, true, "Both: runs the show and films too");

    companion object {
        const val PREF = "role"
        fun parse(s: String?): Role = values().firstOrNull { it.name == s } ?: CAMERA
    }
}

/** Stop is two taps: the first arms it for [windowMs], the second (within that) stops. */
class StopConfirm(private val windowMs: Long = 4_000) {
    private var armedAt: Long? = null
    fun armed(nowMs: Long): Boolean = armedAt?.let { nowMs - it <= windowMs } ?: false
    /** true = stop now. */
    fun press(nowMs: Long): Boolean {
        if (armed(nowMs)) { armedAt = null; return true }
        armedAt = nowMs; return false
    }
    fun reset() { armedAt = null }
}

const val NSD_TYPE = "_videostreamer._tcp."
const val NSD_PREFIX = "videostreamer-"

/** Other phone control rooms seen on the network (their NSD names without the prefix). mine = the name ours registered as. */
fun otherControlRooms(found: Set<String>, mine: String?): List<String> =
    found.filter { it.startsWith(NSD_PREFIX) && it != mine }.map { it.removePrefix(NSD_PREFIX) }.sorted()

/** Columns for the tile grid: 1, 2x2, 3x3, then 4 wide. */
fun gridColumns(n: Int): Int = when { n <= 1 -> 1; n <= 4 -> 2; n <= 9 -> 3; else -> 4 }

fun connectedLine(connected: Int, total: Int): String = when {
    total == 0 -> "No phones yet"
    connected == total -> if (total == 1) "1 phone connected" else "$total phones connected"
    else -> "$connected of $total phones connected"
}

fun clock(seconds: Long): String =
    if (seconds >= 3600) "%d:%02d:%02d".format(seconds / 3600, seconds / 60 % 60, seconds % 60) else "%d:%02d".format(seconds / 60, seconds % 60)

/** The first-run explanation (also behind "How to set up"). */
const val SETUP_HELP = "Phones only, no Pi needed.\n\n" +
    "1. On this phone, turn on the Wi-Fi hotspot (Settings > Hotspot).\n\n" +
    "2. On every camera phone, join that hotspot once. They remember it and join by themselves next time.\n\n" +
    "3. Open video_streamer on every camera phone. They find this phone on their own and appear here.\n\n" +
    "4. Check every picture, then press Start. Stop ends the recording on every phone.\n\n" +
    "Each phone keeps its own 4K file. Copy them off after the show."
