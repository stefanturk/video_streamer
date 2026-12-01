package org.videostreamer.app.stream

/**
 * How long the phone holds each frame (2026-11-30: the photo test put ~0.4 s of the moto's 1.27 s glass-to-glass inside the phone).
 * Each frame carries the camera's capture time (presentationTimeUs). The camera stamps with either nanoTime or boot time
 * (elapsedRealtime, which also counts sleep) depending on the phone, so both are tried and the one that gives 0-5 s is kept.
 * Neither plausible = not counted (never a made-up number). medianMs: the median of the last windowMs, null if none.
 */
class LatencyMeter(private val windowMs: Long = 3000) {
    private val lock = Any()
    private val samples = ArrayDeque<Pair<Long, Int>>()      // (atMs, delay ms)

    fun add(ptsUs: Long, monoUs: Long, realUs: Long, atMs: Long) {
        val d = listOf(monoUs - ptsUs, realUs - ptsUs).firstOrNull { it in 0..MAX_US } ?: return
        synchronized(lock) {
            samples.addLast(atMs to (d / 1000).toInt())
            while (samples.isNotEmpty() && atMs - samples.first().first > windowMs) samples.removeFirst()
        }
    }

    fun medianMs(nowMs: Long): Int? = synchronized(lock) {
        val v = samples.filter { nowMs - it.first <= windowMs }.map { it.second }.sorted()
        if (v.isEmpty()) null else v[v.size / 2]
    }

    companion object { const val MAX_US = 5_000_000L }
}
