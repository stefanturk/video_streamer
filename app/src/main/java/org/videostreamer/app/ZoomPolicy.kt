package org.videostreamer.app

import kotlin.math.abs

object ZoomPolicy {
    /** The same lens steps on the phone and on the iPad. */
    val PRESETS = listOf(0.5f, 1f, 2f, 3f)

    fun clamp(ratio: Float, min: Float, max: Float): Float = ratio.coerceIn(min, max)

    /** Cameras stop just short of a step (the Pixel ultrawide is 0.53): a step that close is shown and goes to the limit. */
    const val STEP_SLACK = 0.1f

    fun availablePresets(min: Float, max: Float): List<Float> = PRESETS.filter { it >= min - STEP_SLACK && it <= max + STEP_SLACK }

    /** Whether the phone shows this lens button (all of them until the camera is bound). */
    fun isOffered(z: Float, range: ClosedFloatingPointRange<Float>?): Boolean =
        range == null || (z >= range.start - STEP_SLACK && z <= range.endInclusive + STEP_SLACK)

    /** The step to light up for the camera's actual ratio (CameraX reports e.g. 1.998 for 2), or null between steps. */
    fun litPreset(actual: Float?): Float? = actual?.let { a -> PRESETS.firstOrNull { abs(it - a) < 0.05f } }
}
