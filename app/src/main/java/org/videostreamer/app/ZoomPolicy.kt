package org.videostreamer.app

object ZoomPolicy {
    val PRESETS = listOf(0.5f, 1f, 2f)

    fun clamp(ratio: Float, min: Float, max: Float): Float = ratio.coerceIn(min, max)

    fun availablePresets(min: Float, max: Float): List<Float> = PRESETS.filter { it in min..max }
}
