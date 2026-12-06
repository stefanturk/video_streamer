package org.videostreamer.app.stream

import android.util.Log
import io.github.thibaultbee.srtdroid.core.Srt
import io.github.thibaultbee.srtdroid.core.enums.SockOpt
import io.github.thibaultbee.srtdroid.core.enums.Transtype
import io.github.thibaultbee.srtdroid.core.models.SrtSocket

sealed class SendState {
    object Connecting : SendState()
    object Connected : SendState()
    data class Disconnected(val reason: String) : SendState()
}

/** One SRT connection. Kept behind an interface so reconnect logic can be tested without a network. */
interface SrtTransport {
    fun connect(host: String, port: Int)
    fun send(chunk: ByteArray)
    fun close()
}

/** srtdroid transport: SRT caller, live mode, LAN latency (from the Video Streamer server, 200 ms default), 1316-byte payloads, no passphrase. */
class RealSrtTransport(private val latencyMs: Int = org.videostreamer.app.DEFAULT_SRT_LATENCY_MS) : SrtTransport {
    private var socket: SrtSocket? = null

    override fun connect(host: String, port: Int) {
        val s = SrtSocket()
        s.setSockFlag(SockOpt.TRANSTYPE, Transtype.LIVE)
        s.setSockFlag(SockOpt.LATENCY, latencyMs)
        s.setSockFlag(SockOpt.PAYLOADSIZE, 1316)
        s.setSockFlag(SockOpt.CONNTIMEO, 3000)
        socket = s
        s.connect(host, port)
    }

    override fun send(chunk: ByteArray) { socket!!.send(chunk) }
    override fun close() { try { socket?.close() } catch (_: Exception) {}; socket = null }

    companion object { init { Srt.startUp() } }
}

/**
 * Sends queued frames over SRT on its own thread. Never touches the camera and never throws into the caller:
 * on any failure it reports Disconnected, waits retryMs and reconnects. After every (re)connect it clears stale
 * frames, asks the encoder for a keyframe, and starts sending at the first keyframe.
 */
class SrtSender(
    private val host: String,
    private val port: Int,
    private val queue: EncodedFrameQueue,
    private val onState: (SendState) -> Unit,
    private val requestKeyframe: () -> Unit,
    private val retryMs: Long = 5000,
    /** Told about each frame just before it goes out (the phone's camera-to-network delay is measured from it). */
    private val onSend: (EncodedFrame) -> Unit = {},
    private val transportFactory: () -> SrtTransport = { RealSrtTransport() },     // last: callers pass it as a trailing lambda
) {
    @Volatile private var running = false
    private var thread: Thread? = null

    fun start() {
        if (running) return
        running = true
        thread = Thread({ loop() }, "srt-sender").also { it.start() }
    }

    fun stop() {
        running = false
        thread?.interrupt()
        thread = null
    }

    private fun loop() {
        var attempt = 0
        while (running) {
            val transport = transportFactory()
            try {
                onState(SendState.Connecting)
                transport.connect(host, port)
                queue.clear()
                requestKeyframe()
                onState(SendState.Connected)
                attempt = 0
                val muxer = TsMuxer()
                var gotKey = false
                while (running) {
                    val frame = queue.take()
                    if (!gotKey) { if (!frame.isKeyframe) continue; gotKey = true }
                    onSend(frame)
                    for (chunk in TsChunker.chunk(muxer.packetize(frame))) transport.send(chunk)
                }
            } catch (e: InterruptedException) {
                break
            } catch (e: Exception) {
                if (!running) break
                Log.w("VS", "srt: ${e.message}")
                onState(SendState.Disconnected(e.message ?: "error"))
            } finally {
                transport.close()
            }
            if (running) try { Thread.sleep(org.videostreamer.app.retryDelayMs(attempt++, retryMs)) } catch (_: InterruptedException) { break }
        }
    }
}
