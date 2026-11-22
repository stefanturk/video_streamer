package org.videostreamer.app.hub

import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.Socket
import java.net.URL

/** The phone control room's HTTP server over a real socket, spoken to the way the camera app speaks (HttpURLConnection). */
class HubServerTest {
    private lateinit var hub: Hub
    private lateinit var server: HubServer
    private var port = 0

    @Before fun up() {
        hub = Hub(HubTest.MemStore())
        server = HubServer(hub, 0, InetAddress.getLoopbackAddress())
        port = server.start()
    }
    @After fun down() { server.stop() }

    private class Res(val code: Int, val body: ByteArray, val type: String?) { fun json() = JSONObject(String(body)) }

    private fun call(method: String, path: String, body: ByteArray? = null, type: String = "application/json", readMs: Int = 10_000): Res {
        val c = URL("http://127.0.0.1:$port$path").openConnection() as HttpURLConnection
        c.requestMethod = method; c.connectTimeout = 2000; c.readTimeout = readMs
        if (body != null) { c.doOutput = true; c.setRequestProperty("Content-Type", type); c.setFixedLengthStreamingMode(body.size); c.outputStream.use { it.write(body) } }
        val code = c.responseCode
        val b = (if (code < 400) c.inputStream else c.errorStream)?.use { it.readBytes() } ?: ByteArray(0)
        return Res(code, b, c.contentType).also { c.disconnect() }
    }

    private fun report(id: String = "pixel-8a-1234", recording: Boolean = false, path: String = "/api/phone/report") =
        call("POST", path, JSONObject().put("id", id).put("model", "Pixel 8a").put("app", "0.27").put("battery_pct", 77)
            .put("charging", true).put("free_gb", 40.0).put("recording", recording).put("follows_record", true).toString().toByteArray())

    private fun cmds(j: JSONObject) = (0 until j.getJSONArray("commands").length()).map { j.getJSONArray("commands").getJSONObject(it).getString("cmd") }

    @Test fun aReportGetsTheRecordState() {
        val r = report()
        assertEquals(200, r.code); assertTrue(r.type!!.startsWith("application/json"))
        val j = r.json()
        assertTrue(j.getBoolean("ok")); assertFalse(j.getBoolean("record")); assertFalse(j.getBoolean("stream"))
    }

    @Test fun startThenTheReplySaysRecordAndStopSaysStopWithRecStop() {
        report()
        assertEquals(200, call("POST", "/api/mode", """{"mode":"record"}""".toByteArray()).code)
        assertTrue(report().json().getBoolean("record"))
        assertEquals(200, call("POST", "/api/mode", """{"mode":"logo"}""".toByteArray()).code)
        val off = report(recording = true).json()
        assertFalse(off.getBoolean("record")); assertTrue(cmds(off).contains("rec_stop"))
    }

    @Test fun startAndStopRefuseAWebPageAndAnythingButJson() {
        report()
        assertEquals(415, call("POST", "/api/mode", """{"mode":"record"}""".toByteArray(), type = "text/plain").code)      // what a web page can send without asking
        assertFalse(hub.show)
        val body = """{"mode":"record"}"""
        val raw = Socket("127.0.0.1", port).use { sock ->
            sock.getOutputStream().write(("POST /api/mode HTTP/1.1\r\nHost: 127.0.0.1\r\nOrigin: http://evil.example\r\nContent-Type: application/json\r\n" +
                "Content-Length: ${body.length}\r\nConnection: close\r\n\r\n$body").toByteArray())
            sock.getOutputStream().flush()
            sock.getInputStream().bufferedReader().readLine()
        }
        assertTrue(raw, raw.contains("403")); assertFalse(hub.show)
        assertEquals(200, call("POST", "/api/mode", body.toByteArray()).code); assertTrue(hub.show)           // the app itself still can
    }

    @Test fun aBadModeIsRefused() {
        assertEquals(400, call("POST", "/api/mode", """{"mode":"stream"}""".toByteArray()).code)
        assertEquals(400, call("POST", "/api/mode", """{}""".toByteArray()).code)
    }

    @Test fun aPhotoGoesUpAndComesBack() {
        report()
        val jpeg = byteArrayOf(-1, -40, -1, -32, 1, 2, 3)
        assertEquals(200, call("POST", "/api/phone/snapshot?id=pixel-8a-1234", jpeg, "image/jpeg").code)
        val got = call("GET", "/snapshot/pixel-8a-1234.jpg")
        assertEquals(200, got.code); assertEquals("image/jpeg", got.type); assertArrayEquals(jpeg, got.body)
        assertEquals(404, call("GET", "/snapshot/nobody.jpg").code)
    }

    @Test fun aPhotoMustBeAJpeg() {
        report()
        assertEquals(400, call("POST", "/api/phone/snapshot?id=pixel-8a-1234", "hello".toByteArray(), "image/jpeg").code)
        assertEquals(400, call("POST", "/api/phone/snapshot", byteArrayOf(-1, -40), "image/jpeg").code)
    }

    @Test fun stateListsTheAnglesAndMakesPhotosFast() {
        report()
        val s = call("GET", "/state").json()
        assertEquals(1, s.getJSONArray("angles").length())
        assertEquals("Pixel 8a", s.getJSONArray("angles").getJSONObject(0).getString("name"))
        assertFalse(s.getBoolean("show")); assertEquals("logo", s.getString("mode")); assertTrue(s.has("server_time"))
        assertEquals(1, report().json().getInt("snapshot_every"))              // someone is looking: a photo every second
    }

    @Test fun aLongPollWakesOnStartWithinASecond() {
        report(path = "/api/phone/poll?wait=0")                                 // the first answer sets what this phone was told
        var got: JSONObject? = null; var ms = 0L
        val th = Thread {
            val t0 = System.nanoTime()
            got = report(path = "/api/phone/poll?wait=20").json()
            ms = (System.nanoTime() - t0) / 1_000_000
        }
        th.start(); Thread.sleep(300)
        call("POST", "/api/mode", """{"mode":"record"}""".toByteArray())
        th.join(5_000)
        assertTrue(got!!.getBoolean("record")); assertTrue("took $ms ms", ms < 1_300)
    }

    @Test fun aLongPollReturnsAfterItsWait() {
        report(path = "/api/phone/poll?wait=0")
        val t0 = System.nanoTime()
        val r = report(path = "/api/phone/poll?wait=1")
        val ms = (System.nanoTime() - t0) / 1_000_000
        assertEquals(200, r.code); assertTrue("took $ms ms", ms in 800..3_000)
    }

    @Test fun garbageGetsAnErrorNotACrash() {
        assertEquals(400, call("POST", "/api/phone/report", "{not json".toByteArray()).code)
        assertEquals(400, call("POST", "/api/phone/report", "[1,2]".toByteArray()).code)
        assertEquals(400, call("POST", "/api/phone/report", """{"model":"no id"}""".toByteArray()).code)
        assertEquals(404, call("GET", "/nope").code)
        assertEquals(404, call("POST", "/api/nope", "{}".toByteArray()).code)
        assertEquals(405, call("GET", "/api/phone/report").code)
        assertEquals(413, call("POST", "/api/phone/report", ByteArray(600_000) { 'a'.code.toByte() }).code)
        assertEquals(200, report().code)                                        // and it still works
    }

    private fun raw(text: String): String = Socket("127.0.0.1", port).use { s ->
        s.soTimeout = 5000
        val o: OutputStream = s.getOutputStream(); o.write(text.toByteArray()); o.flush()
        s.getInputStream().readBytes().toString(Charsets.ISO_8859_1)
    }

    @Test fun brokenRequestsAreAnsweredOrDroppedAndTheServerCarriesOn() {
        assertTrue(raw("HELLO\r\n\r\n").startsWith("HTTP/1.1 400"))
        assertTrue(raw("POST /api/phone/report HTTP/1.1\r\nContent-Length: banana\r\n\r\n").startsWith("HTTP/1.1 400"))
        assertTrue(raw("POST /api/phone/report HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n").startsWith("HTTP/1.1 411"))
        assertTrue(raw("GET /" + "a".repeat(20_000) + " HTTP/1.1\r\n\r\n").startsWith("HTTP/1.1 4"))
        Socket("127.0.0.1", port).close()                                       // connect and hang up at once
        // a body shorter than it said: the server times out that one connection only
        Socket("127.0.0.1", port).use { s -> s.getOutputStream().write("POST /api/phone/report HTTP/1.1\r\nContent-Length: 50\r\n\r\n{".toByteArray()) }
        assertEquals(200, report().code)
    }

    @Test fun stopFreesThePort() {
        server.stop()
        try { Socket("127.0.0.1", port).close(); throw AssertionError("still listening") } catch (e: java.io.IOException) {}
    }
}
