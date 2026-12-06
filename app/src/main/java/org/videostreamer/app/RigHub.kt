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
    /** Why recording is not happening (storage, heat, permission, camera busy), or null. */
    val notice = MutableStateFlow<String?>(null)
    /** Epoch ms when the current recording started, 0 if none. */
    /** Encoder produced a frame in the last 2 s. LIVE is only shown when this is true. */
    val videoFlowing = MutableStateFlow(false)
    @Volatile var recSince = 0L
    /** Camera capture to the network, per frame, while streaming (null when not). */
    @Volatile var sendMeter: org.videostreamer.app.stream.LatencyMeter? = null
    /** Epoch ms of the last answer from the Video Streamer server; the screen says "connected" for 10 s after it. */
    @Volatile var lastContactMs = 0L
    @Volatile var everConnected = false
    @Volatile var zoom = 1f
    /** Feature me is on (as the Pi sees it, or just pressed). */
    val featured = MutableStateFlow(false)
    /** This camera is on the TVs right now (the Video Streamer server says so), whoever put it there. */
    val onAir = MutableStateFlow(false)
    /** The Pi says a show is on (its record wish follows the show). null = not heard yet, or an old server. */
    val showOn = MutableStateFlow<Boolean?>(null)
    /** The Pi says the rig is streaming (Streaming or Recording mode). null = not heard yet, or an old server. */
    val liveOn = MutableStateFlow<Boolean?>(null)
    @Volatile var uplink: Uplink? = null
    @Volatile var camera: RigCamera? = null
    @Volatile var service: RigService? = null
    @Volatile var encoder: StreamEncoder? = null
    @Volatile var monitor: MonitorDecoder? = null
}
