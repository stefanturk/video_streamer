package org.videostreamer.app

import kotlin.math.abs

/** Has the phone been still for a while? Fed by the accelerometer; any movement or touch wakes it at once. Pure, so it is tested without a phone. */
class MotionGate(private val stillAfterMs: Long = STILL_AFTER_MS, private val threshold: Float = THRESHOLD) {
    private var prev: FloatArray? = null
    private var lastMotion = 0L
    private var started = false

    /** One accelerometer reading (m/s^2). Movement = the reading changed by more than the noise of a phone on a stand. */
    @Synchronized fun feed(x: Float, y: Float, z: Float, nowMs: Long) {
        if (!started) { started = true; lastMotion = nowMs }
        val p = prev
        if (p != null && (abs(x - p[0]) + abs(y - p[1]) + abs(z - p[2])) > threshold) lastMotion = nowMs
        prev = floatArrayOf(x, y, z)
    }

    /** A touch counts as movement. */
    @Synchronized fun poke(nowMs: Long) { started = true; lastMotion = nowMs }

    @Synchronized fun isStill(nowMs: Long): Boolean = started && nowMs - lastMotion >= stillAfterMs

    companion object {
        const val STILL_AFTER_MS = 10_000L
        const val THRESHOLD = 0.25f        // hand-held tremor is several times this; a phone on a stand reads well under 0.1
    }
}
