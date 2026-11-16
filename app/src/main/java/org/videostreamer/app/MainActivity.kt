package org.videostreamer.app

import android.Manifest
import android.app.Activity
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView

class MainActivity : Activity() {
    private var running = false
    private lateinit var button: Button
    private lateinit var status: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        status = TextView(this).apply { text = "video_streamer: ready"; textSize = 20f; setTextColor(Color.WHITE); gravity = Gravity.CENTER }
        button = Button(this).apply { text = "Record"; textSize = 36f; setOnClickListener { toggle() } }
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER; setBackgroundColor(Color.BLACK)
            addView(status); addView(button, LinearLayout.LayoutParams(-1, 0, 1f))
        })
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.CAMERA, Manifest.permission.POST_NOTIFICATIONS), 1)
        if (intent.getBooleanExtra("autostart", false)) button.post { toggle() }
    }

    private fun toggle() {
        running = !running
        startForegroundService(RigService.intent(this, if (running) RigService.ACTION_START else RigService.ACTION_STOP)
            .putExtra("dump", intent.getBooleanExtra("dump", false)))
        button.text = if (running) "Stop" else "Record"
        status.text = if (running) "REC (4K)" else "stopped"
    }
}
