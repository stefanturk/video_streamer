package org.videostreamer.app

import kotlin.math.abs

object ZoomPolicy {
    /** The same lens steps on the phone and on the iPad. */
    val PRESETS = listOf(0.5f, 1f, 2f, 3f)

    fun clamp(ratio: Float, min: Float, max: Float): Float = ratio.coerceIn(min, max)

    fun availablePresets(min: Float, max: Float): List<Float> = PRESETS.filter { it in min..max }

    /** The step to light up for the camera's actual ratio (CameraX reports e.g. 1.998 for 2), or null between steps. */
    fun litPreset(actual: Float?): Float? = actual?.let { a -> PRESETS.firstOrNull { abs(it - a) < 0.05f } }
}
