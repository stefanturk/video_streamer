package org.videostreamer.app.hub

import org.json.JSONException
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.atomic.AtomicInteger

/**
 * The smallest HTTP/1.1 server that speaks the phones' protocol (the same routes the Pi serves, vsapp/server.py), on plain
 * java.net so it runs in JVM unit tests. One thread per connection, one request per connection (Connection: close).
 *
 *   POST /api/phone/report            status in, reply out
 *   POST /api/phone/poll?wait=N       the same, held until something changes (N capped at 25 s)
 *   POST /api/phone/snapshot?id=ID    a tile photo (raw JPEG)
 *   GET  /snapshot/ID.jpg             the latest photo
 *   GET  /state                       every phone, the show, needs, missing phones
 *   POST /api/mode {"mode": "record" | "logo"}   Start / Stop
 *
 * Bad JSON -> 400, a body too big -> 413, an unknown route -> 404. A bad request never takes the server down.
 */
class HubServer(private val hub: Hub, private val port: Int = PORT, private val bindAddr: InetAddress? = null) {
    @Volatile private var socket: ServerSocket? = null
    private val active = AtomicInteger(0)

    /** Starts listening; returns the port (useful with port 0 in tests). */
    fun start(): Int {
        socket?.let { return it.localPort }
        val s = ServerSocket()
        s.reuseAddress = true
        try { s.bind(InetSocketAddress(bindAddr, port), 50) } catch (e: Exception) { s.close(); throw e }
        socket = s
        Thread({ acceptLoop(s) }, "hub-accept").also { it.isDaemon = true }.start()
        return s.localPort
    }

    fun stop() { try { socket?.close() } catch (_: Exception) {}; socket = null }

    val running get() = socket?.isClosed == false

    private fun acceptLoop(s: ServerSocket) {
        while (!s.isClosed) {
            val c = try { s.accept() } catch (e: Exception) { if (s.isClosed) return else continue }
            if (active.incrementAndGet() > MAX_CONNECTIONS) {
                Thread({ try { c.soTimeout = 2000; respond(c, 503, "busy") } finally { active.decrementAndGet(); closeQuietly(c) } }, "hub-busy")
                    .also { it.isDaemon = true }.start()
                continue
            }
            Thread({ try { handle(c) } finally { active.decrementAndGet(); closeQuietly(c) } }, "hub-conn").also { it.isDaemon = true }.start()
        }
    }

    private fun closeQuietly(c: Socket) { try { c.close() } catch (_: Exception) {} }

    private class HttpError(val code: Int, msg: String) : Exception(msg)

    private class Request(val method: String, val path: String, val query: String, val headers: Map<String, String>, val input: InputStream)

    private fun handle(c: Socket) {
        var input: InputStream? = null
        try {
            c.soTimeout = READ_TIMEOUT_MS
            input = BufferedInputStream(c.getInputStream())
            val req = try { readHead(input) } catch (e: HttpError) { respond(c, e.code, e.message ?: "bad request"); return }
                ?: return                                                       // connected and hung up
            val (code, type, body) = try { route(req) } catch (e: HttpError) {
                Triple(e.code, JSON, err(e.message ?: "error"))
            } catch (e: JSONException) {
                Triple(400, JSON, err("bad json"))
            } catch (e: IllegalArgumentException) {
                Triple(400, JSON, err(e.message ?: "bad request"))
            } catch (e: java.io.IOException) {
                return                                                          // the phone went away (timeout, reset)
            } catch (e: Exception) {
                Triple(500, JSON, err("server error"))
            }
            write(c, code, type, body)
        } catch (_: Exception) {
            // a phone that walked away mid-answer: nothing to do
        } finally {
            input?.let { lingerClose(c, it) }
        }
    }

    /** Close gently: stop sending, then read what the client still sends (an unread body would make the close a reset, and the
     *  client could lose the answer), for at most a second or 4 MB. */
    private fun lingerClose(c: Socket, input: InputStream) {
        try {
            c.shutdownOutput()
            c.soTimeout = 1000
            val buf = ByteArray(16 * 1024); var left = 4 * 1024 * 1024
            while (left > 0) { val n = input.read(buf); if (n < 0) break; left -= n }
        } catch (_: Exception) {}
    }

    private fun err(msg: String) = JSONObject().put("error", msg).toString().toByteArray()

    private fun respond(c: Socket, code: Int, msg: String) { try { write(c, code, JSON, err(msg)) } catch (_: Exception) {} }

    private fun write(c: Socket, code: Int, type: String, body: ByteArray) {
        val head = "HTTP/1.1 $code ${reason(code)}\r\nContent-Type: $type\r\nContent-Length: ${body.size}\r\n" +
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        val o = c.getOutputStream()
        o.write(head.toByteArray(Charsets.ISO_8859_1)); o.write(body); o.flush()
    }

    private fun reason(code: Int) = when (code) {
        200 -> "OK"; 400 -> "Bad Request"; 404 -> "Not Found"; 405 -> "Method Not Allowed"; 411 -> "Length Required"
        403 -> "Forbidden"; 413 -> "Payload Too Large"; 415 -> "Unsupported Media Type"; 431 -> "Request Header Fields Too Large"; 503 -> "Service Unavailable"; else -> "Error"
    }

    /** One CRLF line, or null at end of stream before anything came. */
    private fun readLine(input: InputStream): String? {
        val b = ByteArrayOutputStream()
        while (true) {
            val ch = input.read()
            if (ch < 0) return if (b.size() == 0) null else b.toString("ISO-8859-1")
            if (ch == '\n'.code) break
            if (ch != '\r'.code) b.write(ch)
            if (b.size() > MAX_LINE) throw HttpError(431, "line too long")
        }
        return b.toString("ISO-8859-1")
    }

    private fun readHead(input: InputStream): Request? {
        val first = readLine(input) ?: return null
        val parts = first.split(' ')
        if (parts.size != 3 || !parts[2].startsWith("HTTP/1.")) throw HttpError(400, "bad request line")
        val headers = HashMap<String, String>()
        while (true) {
            val line = readLine(input) ?: throw HttpError(400, "headers cut off")
            if (line.isEmpty()) break
            if (headers.size >= MAX_HEADERS) throw HttpError(431, "too many headers")
            val i = line.indexOf(':')
            if (i <= 0) throw HttpError(400, "bad header")
            headers[line.substring(0, i).trim().lowercase()] = line.substring(i + 1).trim()
        }
        val target = parts[1]
        return Request(parts[0].uppercase(), target.substringBefore('?'), target.substringAfter('?', ""), headers, input)
    }

    private fun body(req: Request, max: Int): ByteArray {
        if (req.headers["transfer-encoding"] != null) throw HttpError(411, "send a Content-Length")
        val n = req.headers["content-length"]?.let { it.toIntOrNull() ?: throw HttpError(400, "bad Content-Length") } ?: 0
        if (n < 0) throw HttpError(400, "bad Content-Length")
        if (n > max) throw HttpError(413, "too big")
        val out = ByteArray(n)
        var got = 0
        while (got < n) {
            val r = req.input.read(out, got, n - got)
            if (r < 0) throw HttpError(400, "body cut off")
            got += r
        }
        return out
    }

    private fun json(req: Request): JSONObject {
        val b = body(req, MAX_JSON)
        return JSONObject(String(b, Charsets.UTF_8))      // "[1,2]" or junk throws JSONException -> 400
    }

    private fun param(query: String, name: String): String? =
        query.split('&').firstOrNull { it.substringBefore('=') == name }?.substringAfter('=', "")

    private fun route(req: Request): Triple<Int, String, ByteArray> {
        val ok = { j: JSONObject -> Triple(200, JSON, j.toString().toByteArray()) }
        val post = req.method == "POST"; val get = req.method == "GET"
        when (req.path) {
            "/api/phone/report" -> { if (!post) throw HttpError(405, "POST only"); return ok(hub.report(json(req))) }
            "/api/phone/poll" -> {
                if (!post) throw HttpError(405, "POST only")
                val j = json(req)
                val wait = param(req.query, "wait")?.toDoubleOrNull()?.takeIf { it.isFinite() } ?: 4.0
                return ok(hub.poll(j, (wait.coerceIn(0.0, 25.0) * 1000).toLong()))
            }
            "/api/phone/snapshot" -> {
                if (!post) throw HttpError(405, "POST only")
                val data = body(req, MAX_JPEG)                     // read first, so a refusal is not cut off by the unread body
                val id = param(req.query, "id")?.takeIf { ID.matches(it) } ?: throw HttpError(400, "id required")
                if (data.size < 2 || data[0] != 0xFF.toByte() || data[1] != 0xD8.toByte()) throw HttpError(400, "not a jpeg")
                if (!hub.putSnapshot(id, data)) throw HttpError(404, "unknown phone")
                return ok(JSONObject().put("ok", true))
            }
            "/state" -> { if (!get) throw HttpError(405, "GET only"); return ok(hub.stateJson()) }
            "/api/mode" -> {
                if (!post) throw HttpError(405, "POST only")
                // Start/Stop must come from the app, never from a web page open on some other device on this Wi-Fi: a browser always sends
                // an Origin on a POST, and cannot send application/json to another site without a preflight this server never answers.
                if (req.headers["origin"] != null) throw HttpError(403, "not from a web page")
                if (req.headers["content-type"]?.substringBefore(';')?.trim()?.lowercase() != "application/json") throw HttpError(415, "send application/json")
                when (json(req).optString("mode")) {
                    "record" -> hub.setShow(true)
                    "logo" -> hub.setShow(false)
                    else -> throw HttpError(400, "mode is record or logo")
                }
                return ok(JSONObject().put("ok", true).put("show", hub.show).put("mode", if (hub.show) "record" else "logo"))
            }
        }
        SNAP.matchEntire(req.path)?.let { m ->
            if (!get) throw HttpError(405, "GET only")
            val s = hub.snapshot(m.groupValues[1]) ?: throw HttpError(404, "no photo")
            return Triple(200, "image/jpeg", s.first)
        }
        throw HttpError(404, "not found")
    }

    companion object {
        const val PORT = 9200
        const val MAX_JSON = 256 * 1024
        const val MAX_JPEG = 3 * 1024 * 1024
        const val MAX_LINE = 8192
        const val MAX_HEADERS = 64
        const val MAX_CONNECTIONS = 64
        const val READ_TIMEOUT_MS = 10_000
        const val JSON = "application/json"
        private val ID = Regex("""[\w.\-]{1,64}""")
        private val SNAP = Regex("""/snapshot/([\w.\-]{1,64})\.jpg""")
    }
}
