package org.videostreamer.app

import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

object RecordingName {
    fun fileName(timeMs: Long, tz: TimeZone = TimeZone.getDefault()): String {
        val f = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).apply { timeZone = tz }
        return "VS_${f.format(Date(timeMs))}.mp4"
    }
}
