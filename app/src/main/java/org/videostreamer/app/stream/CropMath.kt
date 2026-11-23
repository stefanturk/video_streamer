package org.videostreamer.app.stream

import kotlin.math.exp
import kotlin.math.ln

/** A square-in-picture-units crop window: left/top/size as fractions of the frame, so it keeps the frame's 16:9 shape. */
data class CropWindow(val left: Float, val top: Float, val size: Float)

object CropMath {
    const val MAX_SCALE = 4f

    /** The window for a zoom of `scale` centred on (cx, cy), slid back inside the frame so there are never black bars. */
    fun window(cx: Float, cy: Float, scale: Float): CropWindow {
        val s = 1f / scale.coerceIn(1f, MAX_SCALE)
        val half = s / 2f
        return CropWindow((cx.coerceIn(0f, 1f) - half).coerceIn(0f, 1f - s), (cy.coerceIn(0f, 1f) - half).coerceIn(0f, 1f - s), s)
    }

    /** Starts moving at once and settles gently at the end (ease-out). The stream already runs ~2 s behind the phone, so a gentle START
     *  (smoothstep) read as "nothing happens, then it rushes in". */
    fun ease(p: Float): Float { val x = p.coerceIn(0f, 1f); return 1f - (1f - x) * (1f - x) }
}

/**
 * Eases the stream crop from wherever it is now to a new target over `rampMs` (the hold-to-zoom on the iPad: 4 s in, 4 s out).
 * The scale moves evenly in log space, so 1x->2x feels like a steady push. Called from the uplink thread, read by the GL thread.
 */
class CropAnimator {
    private var fromX = 0.5f; private var fromY = 0.5f; private var fromS = 1f
    private var toX = 0.5f; private var toY = 0.5f; private var toS = 1f
    private var startMs = 0L; private var rampMs = 0L

    @Synchronized fun set(cx: Float, cy: Float, scale: Float, rampMs: Long, nowMs: Long) {
        val (x, y, s) = state(nowMs)
        fromX = x; fromY = y; fromS = s
        toX = cx.coerceIn(0f, 1f); toY = cy.coerceIn(0f, 1f); toS = scale.coerceIn(1f, CropMath.MAX_SCALE)
        // at the whole frame the centre does not show, but easing it from the last zoom's spot made a second zoom lean there first
        if (fromS <= 1.0001f) { fromX = toX; fromY = toY }
        startMs = nowMs; this.rampMs = rampMs.coerceAtLeast(0L)
    }

    @Synchronized fun scaleAt(nowMs: Long): Float = state(nowMs).third

    @Synchronized fun windowAt(nowMs: Long): CropWindow = state(nowMs).let { (x, y, s) -> CropMath.window(x, y, s) }

    private fun state(nowMs: Long): Triple<Float, Float, Float> {
        val p = if (rampMs <= 0L) 1f else (nowMs - startMs).toFloat() / rampMs
        val e = CropMath.ease(p)
        val s = exp(ln(fromS) + (ln(toS) - ln(fromS)) * e)
        return Triple(fromX + (toX - fromX) * e, fromY + (toY - fromY) * e, if (e >= 1f) toS else s)
    }
}
