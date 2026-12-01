package org.videostreamer.app.stream

import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SrtSenderTest {
    private class FakeTransport(val failConnects: AtomicInteger, val sent: CopyOnWriteArrayList<ByteArray>, val failSendOnce: AtomicInteger) : SrtTransport {
        override fun connect(host: String, port: Int) { if (failConnects.getAndDecrement() > 0) throw RuntimeException("unreachable") }
        override fun send(chunk: ByteArray) { if (failSendOnce.getAndDecrement() > 0) throw RuntimeException("broken pipe"); sent += chunk }
        override fun close() {}
    }

    private val states = CopyOnWriteArrayList<SendState>()
    private val sent = CopyOnWriteArrayList<ByteArray>()
    private val keyframeRequests = AtomicInteger()
    private var sender: SrtSender? = null

    private fun make(failConnects: Int = 0, failSend: Int = 0, queue: EncodedFrameQueue = EncodedFrameQueue(30)): Pair<SrtSender, EncodedFrameQueue> {
        val fc = AtomicInteger(failConnects); val fs = AtomicInteger(failSend)
        val s = SrtSender("host", 9000, queue, { states += it }, { keyframeRequests.incrementAndGet() }, retryMs = 30) { FakeTransport(fc, sent, fs) }
        sender = s
        return s to queue
    }

    private fun waitFor(ms: Long = 3000, cond: () -> Boolean) {
        val end = System.currentTimeMillis() + ms
        while (!cond() && System.currentTimeMillis() < end) Thread.sleep(10)
        assertTrue("condition not met in ${ms} ms; states=$states", cond())
    }

    private fun frame(key: Boolean, pts: Long = 1_000_000L) = EncodedFrame(ByteArray(200) { 7 }, pts, key)

    @After fun tearDown() { sender?.stop() }

    @Test fun eachFrameIsToldJustBeforeItGoesOut() {
        val told = CopyOnWriteArrayList<Long>()
        val q = EncodedFrameQueue(30); val fc = AtomicInteger(0); val fs = AtomicInteger(0)
        val s = SrtSender("host", 9000, q, { states += it }, { }, retryMs = 30, onSend = { told += it.ptsUs }) { FakeTransport(fc, sent, fs) }
        sender = s; s.start()
        waitFor { states.any { it is SendState.Connected } }
        q.offer(frame(key = true, pts = 42L)); q.offer(frame(key = false, pts = 43L))
        waitFor { told.size == 2 }
        assertEquals(listOf(42L, 43L), told.toList())
    }

    @Test fun retriesAfterConnectFailureUntilConnected() {
        val (s, _) = make(failConnects = 2)
        s.start()
        waitFor { states.any { it is SendState.Connected } }
        assertEquals(2, states.count { it is SendState.Disconnected })
    }

    @Test fun unreachableDestinationNeverThrowsToCaller() {
        val (s, _) = make(failConnects = 1_000_000)
        s.start()                                   // must not throw
        waitFor { states.count { it is SendState.Disconnected } >= 3 }
        assertTrue(states.none { it is SendState.Connected })
    }

    @Test fun reconnectClearsStaleFramesAndRequestsKeyframe() {
        val q = EncodedFrameQueue(30)
        for (i in 0 until 5) q.offer(frame(key = true, pts = i * 33_333L))   // stale frames from before the connection
        val (s, _) = make(queue = q)
        s.start()
        waitFor { states.any { it is SendState.Connected } }
        assertEquals(1, keyframeRequests.get())
        Thread.sleep(100)
        assertTrue("stale frames must not be sent", sent.isEmpty())
    }

    @Test fun startsSendingAtFirstKeyframeOnly() {
        val (s, q) = make()
        s.start()
        waitFor { states.any { it is SendState.Connected } }
        q.offer(frame(key = false, pts = 1_000_000))
        Thread.sleep(150)
        assertTrue("non-key frame before first keyframe is dropped", sent.isEmpty())
        q.offer(frame(key = true, pts = 1_033_333))
        waitFor { sent.isNotEmpty() }
        assertTrue(sent.all { it.size <= 1316 && it.size % 188 == 0 })
    }

    @Test fun sendFailureTriggersReconnect() {
        val (s, q) = make(failSend = 1)
        s.start()
        waitFor { states.any { it is SendState.Connected } }
        q.offer(frame(key = true))
        waitFor { states.any { it is SendState.Disconnected } }
        waitFor { states.count { it is SendState.Connected } >= 2 }
        assertTrue(keyframeRequests.get() >= 2)
    }
}
