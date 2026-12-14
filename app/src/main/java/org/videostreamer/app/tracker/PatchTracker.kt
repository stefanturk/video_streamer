package org.videostreamer.app.tracker

import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/** One position the tracker found: x is 0..1 across the picture (0 = left edge), conf 0..1. */
data class TrackFix(val id: String, val x: Float, val conf: Float)

/** Whom to follow: the tap point (0..1 across and down the picture) the control room sent. */
data class TrackInit(val id: String, val x: Float, val y: Float)

/**
 * Follows what was tapped by how it looks (2026-12-13): a small window of grey values around the tapped point is remembered, and in every new
 * (small) frame the nearest window that looks the same, by normalised correlation, is where the person went. It is deliberately simple: no model
 * to download, a few hundred thousand additions a frame, no identity and no face. It can be fooled by someone who looks the same standing close,
 * or by the lights changing the person's look a lot; then confidence drops and the lights hold, they never swing. A learned person detector
 * could replace this class behind the same two calls (init, update) without touching anything else.
 *
 * Frames are w*h grey bytes (row by row). Not thread-safe: one thread feeds it.
 */
class PatchTracker(private val w: Int, private val h: Int) {
    private val bw = max(6, w / 8)                      // the window: about an eighth of the picture wide, 40% of it tall (a standing person)
    private val bh = max(10, h * 2 / 5)
    private val searchX = max(4, w / 4)                  // how far it may move between two looks
    private val searchY = max(2, h / 12)
    private var cx = w / 2f
    private var cy = h / 2f
    private var tpl = FloatArray(0)                      // the remembered window, minus its mean
    private var tplNorm = 0f
    var lost = false
        private set

    fun init(frame: ByteArray, nx: Float, ny: Float) {
        cx = (nx.coerceIn(0f, 1f) * w).coerceIn(bw / 2f, w - bw / 2f)
        cy = (ny.coerceIn(0f, 1f) * h).coerceIn(bh / 2f, h - bh / 2f)
        val p = patch(frame, cx.toInt(), cy.toInt())
        remember(p, 1f)
        lost = false
    }

    /** The new position, or null if there is no window yet. When the look is not found any more the position stays where it was and conf is low. */
    fun update(frame: ByteArray): Pair<Float, Float>? {
        if (tpl.isEmpty()) return null
        var best = -2f; var bx = cx.toInt(); var by = cy.toInt()
        val x0 = max(bw / 2, cx.toInt() - searchX); val x1 = min(w - bw / 2, cx.toInt() + searchX)
        val y0 = max(bh / 2, cy.toInt() - searchY); val y1 = min(h - bh / 2, cy.toInt() + searchY)
        for (y in y0..y1) for (x in x0..x1) {
            val s = score(frame, x, y)
            if (s > best) { best = s; bx = x; by = y }
        }
        val conf = best.coerceIn(0f, 1f)
        if (conf >= (if (lost) 0.6f else 0.5f)) {
            cx = bx.toFloat(); cy = by.toFloat(); lost = false
            if (conf >= 0.8f) remember(patch(frame, bx, by), 0.1f)     // keep up with slow changes of light and pose, never learn from a doubtful match
        } else lost = true
        return cx / w to conf
    }

    val x: Float get() = cx / w

    // The window's grey values on a grid of every second pixel, minus their mean.
    private fun patch(frame: ByteArray, mx: Int, my: Int): FloatArray {
        val out = FloatArray(((bw + 1) / 2) * ((bh + 1) / 2)); var i = 0; var sum = 0f
        val left = mx - bw / 2; val top = my - bh / 2
        for (r in 0 until bh step 2) for (c in 0 until bw step 2) { val v = (frame[(top + r) * w + left + c].toInt() and 0xFF).toFloat(); out[i++] = v; sum += v }
        val mean = sum / out.size
        for (k in out.indices) out[k] -= mean
        return out
    }

    private fun remember(p: FloatArray, weight: Float) {
        tpl = if (tpl.size != p.size || weight >= 1f) p else FloatArray(p.size) { tpl[it] * (1 - weight) + p[it] * weight }
        var s = 0f; for (v in tpl) s += v * v
        tplNorm = sqrt(s)
    }

    private fun score(frame: ByteArray, mx: Int, my: Int): Float {
        val left = mx - bw / 2; val top = my - bh / 2
        var sum = 0f; var n = 0
        for (r in 0 until bh step 2) for (c in 0 until bw step 2) { sum += (frame[(top + r) * w + left + c].toInt() and 0xFF); n++ }
        val mean = sum / n
        var dot = 0f; var sq = 0f; var i = 0
        for (r in 0 until bh step 2) for (c in 0 until bw step 2) {
            val v = (frame[(top + r) * w + left + c].toInt() and 0xFF) - mean
            dot += v * tpl[i++]; sq += v * v
        }
        val denom = tplNorm * sqrt(sq)
        return if (denom < 1e-3f) 0f else dot / denom           // a flat window (nothing to see) matches nothing
    }
}

/**
 * Every tapped person's tracker, driven by small grey frames. [setPeople] is the control room's list (it arrives with every status reply);
 * a person is (re)started only when their tap point moved, so the same list again changes nothing.
 */
class TrackerCore {
    private val trackers = LinkedHashMap<String, PatchTracker>()
    private val wanted = LinkedHashMap<String, TrackInit>()
    private val started = HashMap<String, TrackInit>()
    private var w = 0; private var h = 0

    fun setPeople(people: List<TrackInit>) {
        wanted.clear(); people.forEach { wanted[it.id] = it }
        trackers.keys.retainAll(wanted.keys); started.keys.retainAll(wanted.keys)
    }

    val active: Boolean get() = wanted.isNotEmpty()

    fun onFrame(luma: ByteArray, fw: Int, fh: Int): List<TrackFix> {
        if (wanted.isEmpty() || luma.size < fw * fh) return emptyList()
        if (fw != w || fh != h) { w = fw; h = fh; trackers.clear(); started.clear() }
        val out = ArrayList<TrackFix>()
        for ((id, want) in wanted) {
            val prev = started[id]
            var t = trackers[id]
            if (t == null || prev == null || abs(prev.x - want.x) > 0.02f || abs(prev.y - want.y) > 0.02f) {
                t = PatchTracker(w, h).also { it.init(luma, want.x, want.y) }
                trackers[id] = t; started[id] = want
                out += TrackFix(id, t.x, 1f)
                continue
            }
            val r = t.update(luma) ?: continue
            out += TrackFix(id, r.first, r.second)
        }
        return out
    }
}
