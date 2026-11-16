package org.videostreamer.app

import kotlinx.coroutines.flow.MutableStateFlow
import org.videostreamer.app.camera.RigCamera
import org.videostreamer.app.stream.MonitorDecoder
import org.videostreamer.app.stream.StreamEncoder

/** In-process meeting point between RigService (owns the camera) and the Activity (UI + monitor surface). */
object RigHub {
    val running = MutableStateFlow(false)
    @Volatile var camera: RigCamera? = null
    @Volatile var encoder: StreamEncoder? = null
    @Volatile var monitor: MonitorDecoder? = null
}
