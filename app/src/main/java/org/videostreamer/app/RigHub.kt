package org.videostreamer.app

import kotlinx.coroutines.flow.MutableStateFlow
import org.videostreamer.app.camera.RigCamera
import org.videostreamer.app.stream.MonitorDecoder
import org.videostreamer.app.stream.SendState
import org.videostreamer.app.stream.StreamEncoder

/** In-process meeting point between RigService (owns the camera) and the Activity (UI + monitor surface). */
object RigHub {
    /** Camera + stream encoder are on (live view works). */
    val running = MutableStateFlow(false)
    /** The 4K file is being written. */
    val recording = MutableStateFlow(false)
    /** null = not streaming; otherwise the SRT connection state. */
    val sendState = MutableStateFlow<SendState?>(null)
    @Volatile var camera: RigCamera? = null
    @Volatile var encoder: StreamEncoder? = null
    @Volatile var monitor: MonitorDecoder? = null
}
