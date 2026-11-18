package org.videostreamer.app

import org.videostreamer.app.stream.SendState

/** Things the rig checks about the phone while it runs. thermal = PowerManager thermal status (3 SEVERE, 4 CRITICAL). */
data class Conditions(val freeBytes: Long, val batteryPct: Int, val thermal: Int, val charging: Boolean = false)

sealed class Action {
    object StopStream : Action()
    object StopRecording : Action()
}

/** Pure safety rules. The 4K file is protected last: heat stops the stream first, then the recording. */
object RigPolicy {
    /** Use the phone up: a start needs ~300 MB, the file is closed cleanly at 150 MB (the gap stops start/stop flapping). */
    const val MIN_START_BYTES = 300_000_000L
    const val MIN_RUN_BYTES = 150_000_000L
    /** Record and stream down to this, then close the file cleanly so it is not lost when the phone dies (the owner: "let it go all the way"). */
    const val STOP_RECORDING_BATTERY = 1
    /** Hysteresis: a start off the charger needs this much, so a battery that rebounds from 1% does not restart a tiny file. A charger lifts it. */
    const val START_BATTERY = 5
    const val THERMAL_SEVERE = 3
    const val THERMAL_CRITICAL = 4
    const val CAMERA_ERROR = "camera busy or unavailable"

    fun refuseStart(freeBytes: Long, batteryPct: Int = 100, charging: Boolean = true, thermal: Int = 0): String? = when {
        freeBytes < MIN_START_BYTES -> "storage full"
        thermal >= THERMAL_CRITICAL -> "too hot"
        !charging && batteryPct < START_BATTERY -> "battery too low"
        else -> null
    }

    fun actions(c: Conditions, recording: Boolean, streaming: Boolean): List<Action> {
        val out = mutableListOf<Action>()
        val batteryDying = !c.charging && c.batteryPct <= STOP_RECORDING_BATTERY
        if (streaming && c.thermal >= THERMAL_SEVERE) out += Action.StopStream
        if (recording && (c.thermal >= THERMAL_CRITICAL || c.freeBytes < MIN_RUN_BYTES || batteryDying)) {
            if (streaming && Action.StopStream !in out) out += Action.StopStream
            out += Action.StopRecording
        }
        return out
    }

    fun missingPermissionNotice(camera: Boolean, notifications: Boolean): String? = when {
        !camera -> "camera permission needed"
        !notifications -> "notification permission needed"
        else -> null
    }
}

/**
 * A recording the safety loop stopped (battery, space, heat) stays stopped: the server keeps saying "record" all show long and the battery
 * reading rebounds when the load drops, so without this the phone would restart into many tiny files. It is lifted by a charger or when the
 * server says the show is over (the next Start show starts clean).
 */
class RecordLatch {
    @Volatile private var latched = false
    fun tripped() { latched = true }
    fun reset() { latched = false }
    fun allows(charging: Boolean): Boolean { if (latched && charging) latched = false; return !latched }
}

/** Bounded camera-open retries so a camera held by another app does not loop forever. */
class CameraRetry(private val maxAttempts: Int) {
    private var used = 0
    fun shouldRetry(): Boolean = if (used < maxAttempts) { used++; true } else false
}

fun isLive(send: SendState?, videoFlowing: Boolean = true): Boolean = send is SendState.Connected && videoFlowing

fun statusLine(recording: Boolean, recSeconds: Long, send: SendState?, notice: String?, videoFlowing: Boolean = true): String {
    if (!recording) return if (notice != null) "Not recording: $notice" else "Ready"
    val clock = if (recSeconds >= 3600) "%d:%02d:%02d".format(recSeconds / 3600, recSeconds / 60 % 60, recSeconds % 60)
    else "%02d:%02d".format(recSeconds / 60, recSeconds % 60)
    val tail = when (send) {
        null -> ""
        SendState.Connected -> if (videoFlowing) " · LIVE" else " · no video"
        SendState.Connecting -> " · stream connecting"
        is SendState.Disconnected -> " · stream reconnecting"
    }
    return "REC $clock$tail"
}
