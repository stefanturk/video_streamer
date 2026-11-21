package org.videostreamer.app.hub

import android.app.AlertDialog
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/** 16:9 picture. */
private class AspectImage(ctx: Context) : ImageView(ctx) {
    override fun onMeasure(w: Int, h: Int) {
        val width = MeasureSpec.getSize(w)
        setMeasuredDimension(width, width * 9 / 16)
    }
}

/**
 * The phone control room, laid out like the iPad's but only what a phones-only show needs: a tile per phone (its picture,
 * recording or not, battery, free space, connected or not, alerts), Start and Stop for every phone at once, how many are
 * connected, what needs a hand, and who has not turned up. No streaming, no copying.
 */
class ControlRoomView(ctx: Context, private val hub: Hub, private val actions: Actions) : LinearLayout(ctx) {
    interface Actions {
        /** null = this phone does not film (no camera view to go back to). */
        val canFilm: Boolean
        fun backToCamera()
        fun chooseRole()
        fun showHelp()
    }

    private val grid = LinearLayout(ctx).apply { orientation = VERTICAL; setPadding(10, 10, 10, 10) }
    private val empty = TextView(ctx).apply {
        textSize = 20f; setTextColor(Color.rgb(170, 170, 170)); gravity = Gravity.CENTER; setPadding(40, 120, 40, 40)
        text = "No camera phones yet.\n\nOpen video_streamer on each camera phone, on this phone's hotspot."
    }
    private val tiles = LinkedHashMap<String, Tile>()
    private var layoutKey = ""
    private val stop = StopConfirm()

    private val otherCard = card(RED, Color.WHITE)
    private val problemCard = card(RED, Color.WHITE)
    private val header = TextView(ctx).apply { textSize = 18f; setTextColor(Color.rgb(200, 200, 200)); gravity = Gravity.CENTER; setPadding(0, 6, 0, 6) }
    private val showLine = TextView(ctx).apply {
        textSize = 22f; gravity = Gravity.CENTER; setPadding(10, 18, 10, 18); setTypeface(typeface, Typeface.BOLD)
    }
    private val startBtn = bigButton("START", GREEN) { if (!hub.show) { hub.setShow(true); stop.reset(); refresh() } }
    private val stopBtn = bigButton("STOP", RED) {
        if (hub.show && stop.press(System.currentTimeMillis())) hub.setShow(false)
        refresh()
    }
    private val needsCard = card(AMBER, Color.BLACK).apply { gravity = Gravity.START }
    private val missingCard = card(Color.rgb(45, 45, 45), Color.rgb(220, 220, 220)).apply {
        gravity = Gravity.START
        setOnClickListener {
            AlertDialog.Builder(context).setMessage("Forget the phones that have not turned up? They come back as soon as they connect.")
                .setPositiveButton("Forget") { _, _ -> hub.forgetMissing(); refresh() }.setNegativeButton("Keep", null).show()
        }
    }
    private val cameraBtn = smallButton("Camera view") { actions.backToCamera() }

    init {
        orientation = HORIZONTAL
        setBackgroundColor(Color.BLACK)
        val scroll = ScrollView(ctx).apply { addView(FrameLayout(ctx).apply { addView(grid, -1, -2); addView(empty, -1, -2) }) }
        addView(scroll, LayoutParams(0, -1, 1f))
        val side = LinearLayout(ctx).apply {
            orientation = VERTICAL; setPadding(14, 24, 14, 24)
            addView(TextView(ctx).apply {
                text = "CONTROL ROOM"; textSize = 14f; setTextColor(Color.rgb(140, 140, 140)); gravity = Gravity.CENTER; letterSpacing = 0.15f
            }, LayoutParams(-1, -2))
            addView(otherCard, LayoutParams(-1, -2).apply { topMargin = 10 })
            addView(problemCard, LayoutParams(-1, -2).apply { topMargin = 10 })
            addView(header, LayoutParams(-1, -2).apply { topMargin = 6 })
            addView(showLine, LayoutParams(-1, -2).apply { topMargin = 6 })
            addView(startBtn, LayoutParams(-1, -2).apply { topMargin = 12 })
            addView(stopBtn, LayoutParams(-1, -2).apply { topMargin = 12 })
            addView(needsCard, LayoutParams(-1, -2).apply { topMargin = 16 })
            addView(missingCard, LayoutParams(-1, -2).apply { topMargin = 12 })
            addView(LinearLayout(ctx).apply {
                orientation = HORIZONTAL
                addView(cameraBtn, LayoutParams(0, -2, 1f).apply { rightMargin = 6 })
                addView(smallButton("Setup") { actions.chooseRole() }, LayoutParams(0, -2, 1f).apply { rightMargin = 6 })
                addView(smallButton("Help") { actions.showHelp() }, LayoutParams(0, -2, 1f))
            }, LayoutParams(-1, -2).apply { topMargin = 20 })
        }
        addView(ScrollView(ctx).apply { setBackgroundColor(Color.rgb(18, 18, 18)); addView(side, -1, -2) }, LayoutParams(420, -1))
    }

    private fun rounded(color: Int, radius: Float = 28f) = GradientDrawable().apply { setColor(color); cornerRadius = radius }

    private fun card(bg: Int, fg: Int) = TextView(context).apply {
        textSize = 17f; setTextColor(fg); gravity = Gravity.CENTER; setPadding(18, 16, 18, 16); background = rounded(bg); visibility = GONE
    }

    private fun bigButton(label: String, color: Int, onTap: () -> Unit) = Button(context).apply {
        text = label; textSize = 26f; isAllCaps = false; stateListAnimator = null; setPadding(0, 34, 0, 34)
        setTypeface(typeface, Typeface.BOLD); background = rounded(color); setTextColor(Color.WHITE); setOnClickListener { onTap() }
    }

    private fun smallButton(label: String, onTap: () -> Unit) = Button(context).apply {
        text = label; textSize = 14f; isAllCaps = false; stateListAnimator = null; minHeight = 0; minimumHeight = 0; setPadding(4, 16, 4, 16)
        background = rounded(Color.rgb(50, 50, 50)); setTextColor(Color.WHITE); setOnClickListener { onTap() }
    }

    /** Called every second while the screen is up. */
    fun refresh() {
        hub.viewerSeen()                                     // someone is looking: photos every second
        val v = hub.view()
        val now = System.currentTimeMillis()
        val others = HubHolder.otherRooms.value
        otherCard.visibility = if (others.isEmpty()) GONE else VISIBLE
        otherCard.text = "ANOTHER CONTROL ROOM IS ON\n${others.joinToString()}\nUse one. Set the other phone to Camera (Setup)."
        val problem = HubHolder.serverProblem.value ?: if (!HubHolder.running) "Control room starting..." else null
        problemCard.visibility = if (problem == null) GONE else VISIBLE
        problemCard.text = problem ?: ""
        header.text = connectedLine(v.connected, v.tiles.size)
        val armed = stop.armed(now)
        if (v.show) {
            val secs = if (v.showSinceMs > 0) (now - v.showSinceMs) / 1000 else 0
            val recording = v.tiles.count { it.recording && !it.offline }
            showLine.text = "● RECORDING  ${clock(secs)}\n$recording of ${v.tiles.size} phones recording"
            showLine.setTextColor(Color.rgb(255, 120, 120)); showLine.background = rounded(Color.rgb(70, 20, 24))
        } else {
            showLine.text = "Not recording"
            showLine.setTextColor(Color.WHITE); showLine.background = rounded(Color.rgb(34, 34, 34))
        }
        startBtn.isEnabled = !v.show
        startBtn.alpha = if (v.show) 0.35f else 1f
        stopBtn.isEnabled = v.show
        stopBtn.alpha = if (v.show) 1f else 0.35f
        stopBtn.text = if (armed && v.show) "TAP AGAIN TO STOP" else "STOP"
        stopBtn.background = rounded(if (armed && v.show) Color.rgb(255, 60, 60) else RED)
        needsCard.visibility = if (v.needs.isEmpty()) GONE else VISIBLE
        needsCard.text = "Needs attention\n" + v.needs.joinToString("\n") { "• ${it.name}: ${it.need.text}" }
        missingCard.visibility = if (v.missing.isEmpty()) GONE else VISIBLE
        missingCard.text = "Not here yet (tap to forget)\n" + v.missing.joinToString("\n") { "• $it" }
        cameraBtn.visibility = if (actions.canFilm) VISIBLE else GONE
        layoutTiles(v.tiles.map { it.id })
        for (t in v.tiles) tiles[t.id]?.show(t)
    }

    /** Rebuild the grid only when the set of phones (or the column count) changes; otherwise tiles update in place. */
    private fun layoutTiles(ids: List<String>) {
        val cols = gridColumns(ids.size)
        val key = "$cols|" + ids.joinToString(",")
        empty.visibility = if (ids.isEmpty()) VISIBLE else GONE
        if (key == layoutKey) return
        layoutKey = key
        tiles.keys.retainAll(ids.toSet())
        for (id in ids) tiles.getOrPut(id) { Tile(context, id) }
        grid.removeAllViews()
        for (row in ids.chunked(cols)) {
            val line = LinearLayout(context).apply { orientation = HORIZONTAL }
            for (id in row) { val t = tiles[id]!!; (t.root.parent as? LinearLayout)?.removeView(t.root); line.addView(t.root, LayoutParams(0, -2, 1f).apply { setMargins(6, 6, 6, 6) }) }
            repeat(cols - row.size) { line.addView(View(context), LayoutParams(0, 1, 1f).apply { setMargins(6, 6, 6, 6) }) }
            grid.addView(line, LayoutParams(-1, -2))
        }
    }

    private inner class Tile(ctx: Context, val id: String) {
        private val picture = AspectImage(ctx).apply { scaleType = ImageView.ScaleType.FIT_CENTER; setBackgroundColor(Color.rgb(12, 12, 12)) }
        private val rec = TextView(ctx).apply {
            text = "● REC"; textSize = 14f; setTextColor(Color.WHITE); setPadding(14, 4, 14, 4); setTypeface(typeface, Typeface.BOLD)
            background = rounded(Color.rgb(220, 30, 40), 14f); visibility = GONE
        }
        private val gone = TextView(ctx).apply {
            text = "NOT CONNECTED"; textSize = 18f; setTextColor(Color.WHITE); gravity = Gravity.CENTER; setTypeface(typeface, Typeface.BOLD)
            setBackgroundColor(Color.argb(170, 0, 0, 0)); visibility = GONE
        }
        private val age = TextView(ctx).apply { textSize = 12f; setTextColor(Color.rgb(200, 200, 200)); setPadding(10, 2, 10, 2); setBackgroundColor(Color.argb(140, 0, 0, 0)) }
        private val name = TextView(ctx).apply { textSize = 16f; setTextColor(Color.WHITE); setTypeface(typeface, Typeface.BOLD); maxLines = 1 }
        private val facts = TextView(ctx).apply { textSize = 14f; setTextColor(Color.rgb(190, 190, 190)) }
        private val chips = LinearLayout(ctx).apply { orientation = VERTICAL }
        private var shownSnapMs = -1L
        private var bitmap: Bitmap? = null
        val root = LinearLayout(ctx).apply {
            orientation = VERTICAL; background = rounded(Color.rgb(28, 28, 28), 18f); setPadding(8, 8, 8, 10)
            addView(FrameLayout(ctx).apply {
                addView(picture, -1, -2)
                addView(gone, FrameLayout.LayoutParams(-1, -1))
                addView(rec, FrameLayout.LayoutParams(-2, -2, Gravity.TOP or Gravity.START).apply { setMargins(8, 8, 0, 0) })
                addView(age, FrameLayout.LayoutParams(-2, -2, Gravity.BOTTOM or Gravity.END))
            }, LayoutParams(-1, -2))
            addView(name, LayoutParams(-1, -2).apply { topMargin = 6 })
            addView(facts, LayoutParams(-1, -2))
            addView(chips, LayoutParams(-1, -2).apply { topMargin = 4 })
            setOnLongClickListener { forgetAsk(); true }
        }
        private var current: TileView? = null

        private fun forgetAsk() {
            val t = current ?: return
            if (!t.offline) return
            AlertDialog.Builder(context).setMessage("Take ${t.name} off the screen? It comes back if it connects again.")
                .setPositiveButton("Remove") { _, _ -> hub.forget(id); refresh() }.setNegativeButton("Keep", null).show()
        }

        fun show(t: TileView) {
            current = t
            if (t.snapshotMs != shownSnapMs) {
                shownSnapMs = t.snapshotMs
                hub.snapshot(id)?.first?.let { b ->
                    try { BitmapFactory.decodeByteArray(b, 0, b.size)?.let { bm -> picture.setImageBitmap(bm); bitmap?.recycle(); bitmap = bm } } catch (_: Exception) {}
                }
            }
            picture.alpha = if (t.offline) 0.35f else 1f
            gone.visibility = if (t.offline) VISIBLE else GONE
            rec.visibility = if (t.recording && !t.offline) VISIBLE else GONE
            rec.text = "● REC" + (t.recSeconds?.let { "  ${clock(it.toLong())}" } ?: "")
            val a = t.snapshotAgeS
            age.visibility = if (a == null || a > 15) VISIBLE else GONE
            age.text = if (a == null) "no picture yet" else "picture ${a.toLong()} s old"
            name.text = t.name
            val bat = t.batteryPct?.let { "$it%" + if (t.charging) " charging" else "" } ?: "battery ?"
            val free = t.freeGb?.let { "%.0f GB free".format(it) } ?: "space ?"
            val conn = if (t.offline) "not connected" else "connected"
            facts.text = "$bat · $free · $conn"
            facts.setTextColor(if (t.offline) Color.rgb(255, 130, 130) else Color.rgb(190, 190, 190))
            chips.removeAllViews()
            for (al in t.alerts.take(3)) chips.addView(TextView(context).apply {
                text = al.text; textSize = 13f; setPadding(12, 6, 12, 6)
                setTextColor(if (al.level == "bad") Color.WHITE else Color.BLACK)
                background = rounded(if (al.level == "bad") RED else AMBER, 14f)
            }, LayoutParams(-1, -2).apply { topMargin = 4 })
            if (t.alerts.size > 3) chips.addView(TextView(context).apply { text = "+${t.alerts.size - 3} more"; textSize = 12f; setTextColor(Color.GRAY) })
        }
    }

    companion object {
        val RED = Color.rgb(190, 20, 30)
        val AMBER = Color.rgb(255, 190, 40)
        val GREEN = Color.rgb(30, 160, 70)
    }
}
