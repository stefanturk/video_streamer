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
        // compared with a slow average, not the last reading: rumble shakes the reading to and fro round the same place,
        // a pick-up moves it away
        val p = prev
        if (p == null) { prev = floatArrayOf(x, y, z); return }
        if ((abs(x - p[0]) + abs(y - p[1]) + abs(z - p[2])) > threshold) lastMotion = nowMs
        p[0] += (x - p[0]) * SMOOTH; p[1] += (y - p[1]) * SMOOTH; p[2] += (z - p[2]) * SMOOTH
    }

    /** One gyroscope reading (rad/s). Picking up or tilting the phone turns it; bass through a stand shakes it but hardly turns it. */
    @Synchronized fun feedGyro(x: Float, y: Float, z: Float, nowMs: Long) {
        if (!started) { started = true; lastMotion = nowMs }
        if (x * x + y * y + z * z > GYRO_THRESHOLD * GYRO_THRESHOLD) lastMotion = nowMs
    }

    /** A touch counts as movement. */
    @Synchronized fun poke(nowMs: Long) { started = true; lastMotion = nowMs }

    @Synchronized fun isStill(nowMs: Long): Boolean = started && nowMs - lastMotion >= stillAfterMs

    companion object {
        const val STILL_AFTER_MS = 10_000L
        const val THRESHOLD = 1.5f         // a jolt (2026-11-19: was 0.25, which bass rumbling through a stand could beat)
        const val SMOOTH = 0.1f
        const val GYRO_THRESHOLD = 0.5f    // rad/s: picking up or tilting the phone; rumble turns it far less
    }
}

/** Is the phone upside down (landscape, the other way round)? Gravity along the screen's x axis: about +9.8 right side up, -9.8 upside down
 *  (read from a Pixel 8a, 2026-11-29). Hysteresis, so a phone held near the middle does not flicker. */
fun upsideDown(was: Boolean, gravityX: Float): Boolean = if (was) gravityX < -3f else gravityX < -6f
