package org.videostreamer.app

import android.content.Context
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.util.Log
import org.json.JSONObject
import java.io.FileInputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/** One of our 4K files as reported to the Video Streamer server. [sha] is known once we have hashed it; [pending] = still being written / unfinished. */
data class FileInfo(val id: Long, val name: String, val size: Long, val t: Long, val sha: String?, val pending: Boolean)
data class UploadInfo(val id: Long, val name: String, val sent: Long, val size: Long, val state: String)
/** What the Pi wants uploaded now: this file, to this url, with this single-use token. */
data class CollectItem(val id: Long, val name: String, val size: Long, val url: String, val token: String)

const val MAX_REPORTED_FILES = 200
const val UPLOAD_CHUNK = 8L shl 20

fun parseCollectItem(o: JSONObject?): CollectItem? {
    if (o == null || !o.has("id") || !o.has("size")) return null
    val id = o.optLong("id", -1); val size = o.optLong("size", -1)
    val name = o.optString("name"); val url = o.optString("url"); val token = o.optString("token")
    if (id < 0 || size <= 0 || name.isEmpty() || token.isEmpty() || !(url.startsWith("http://") || url.startsWith("https://"))) return null
    if (o.opt("id") !is Number || o.opt("size") !is Number) return null
    return CollectItem(id, name, size, url, token)
}

/** Our files for the report: finished or not, newest first, capped. The file being written is always flagged pending. */
fun reportableFiles(files: List<SavedFile>, current: String?, shaOf: (SavedFile) -> String?): List<FileInfo> =
    files.filter { it.name.startsWith("VS_") && it.sizeBytes > 0 }
        .sortedByDescending { it.id }.take(MAX_REPORTED_FILES)
        .map { FileInfo(it.id, it.name, it.sizeBytes, it.modifiedS, shaOf(it), it.pending || it.name == current) }

/** Uploading is hot work: only while cool and never while the phone streams for a show. No battery gate (the owner): it resumes later, so
 *  it simply carries on until the recording rules or the phone itself say stop. */
fun uploadAllowed(thermal: Int, streaming: Boolean): Boolean = !streaming && thermal < 3

enum class OfferAction { Start, Ignore, StopOld }

/** The Pi handed us an upload. Never two writers on one file: a different token while one runs asks the old one to stop first
 *  (the next reply starts the new one), and the same token is just the Pi repeating itself. */
fun offerAction(itemToken: String, runningToken: String?, alive: Boolean): OfferAction = when {
    !alive -> OfferAction.Start
    itemToken == runningToken -> OfferAction.Ignore
    else -> OfferAction.StopOld
}

/** Why this file may NOT be deleted now (null = fine). Verified copies only, unless the iPad forced it. */
fun deleteVerdict(f: SavedFile?, name: String, size: Long, current: String?, copiedSha: String?, force: Boolean): String? = when {
    f == null -> "gone"
    f.name != name || f.sizeBytes != size -> "changed"
    f.pending -> "still being written"
    f.name == current -> "recording now"
    !force && copiedSha == null -> "not verified on this phone"
    else -> null
}

fun orphanedPending(files: List<SavedFile>, current: String?): List<SavedFile> =
    files.filter { it.name.startsWith("VS_") && it.pending && it.name != current }

// --- the resumable upload ---------------------------------------------------------------------------------------------------
data class TransportResult(val code: Int, val received: Long, val state: String)

interface UploadTransport {
    fun head(url: String): TransportResult
    fun put(url: String, offset: Long, body: ByteArray, sha: String?): TransportResult
}

interface FileSource {
    fun size(): Long
    fun read(offset: Long, max: Int): ByteArray
    fun sha256(): String
}

enum class UploadOutcome { VERIFIED, FAILED, CANCELLED }

object Uploader {
    /**
     * Send [item] to the helper in pieces. Asks the helper how much it already has (so a phone that died, or a dropped Wi-Fi, carries
     * on from there), sends the rest, and puts the file's SHA-256 on the last piece. Only the helper saying "verified" counts.
     */
    fun run(item: CollectItem, src: FileSource, tr: UploadTransport, progress: (Long) -> Unit, cancelled: () -> Boolean, chunk: Long = UPLOAD_CHUNK): UploadOutcome {
        if (src.size() != item.size) return UploadOutcome.FAILED                    // not the file the Pi announced
        val head = tr.head(item.url)
        if (head.state == "verified" || head.code == 410) return UploadOutcome.VERIFIED
        if (head.code != 200) return UploadOutcome.FAILED
        var got = head.received.coerceIn(0, item.size)
        var restarts = 0
        val sha = src.sha256()
        while (got < item.size) {
            if (cancelled()) return UploadOutcome.CANCELLED
            val piece = src.read(got, minOf(chunk, item.size - got).toInt())
            if (piece.isEmpty()) return UploadOutcome.FAILED
            val last = got + piece.size >= item.size
            val r = tr.put(item.url, got, piece, if (last) sha else null)
            when {
                r.code == 410 || r.state == "verified" -> { progress(item.size); return UploadOutcome.VERIFIED }
                r.code == 409 -> got = r.received.coerceIn(0, item.size)           // the helper has a different amount: go from there
                r.code == 422 -> { if (++restarts > 1) return UploadOutcome.FAILED; got = 0 }    // hash mismatch: it threw the file away
                r.code == 200 -> { got = r.received.coerceAtMost(item.size); progress(got) }
                else -> return UploadOutcome.FAILED
            }
        }
        return UploadOutcome.FAILED                                                // all sent but the helper never said verified
    }
}

// --- Android plumbing (thin; the logic above is what the tests cover) ---------------------------------------------------------
class HttpUploadTransport : UploadTransport {
    private fun result(c: HttpURLConnection, bodyState: Boolean): TransportResult {
        val code = c.responseCode
        val got = c.getHeaderField("X-Received")?.toLongOrNull() ?: 0L
        var state = c.getHeaderField("X-State") ?: ""
        if (bodyState) {
            val stream = if (code in 200..299) c.inputStream else c.errorStream
            val body = try { stream?.use { it.readBytes() }?.let { String(it) } ?: "" } catch (e: Exception) { "" }
            state = try { JSONObject(body).optString("state", state) } catch (e: Exception) { state }
        }
        return TransportResult(code, got, state)
    }

    override fun head(url: String): TransportResult {
        val c = URL(url).openConnection() as HttpURLConnection
        return try { c.requestMethod = "HEAD"; c.connectTimeout = 5000; c.readTimeout = 10000; result(c, false) }
        catch (e: Exception) { TransportResult(-1, 0, "") } finally { c.disconnect() }
    }

    override fun put(url: String, offset: Long, body: ByteArray, sha: String?): TransportResult {
        val c = URL("$url?offset=$offset").openConnection() as HttpURLConnection
        return try {
            c.requestMethod = "PUT"; c.doOutput = true; c.connectTimeout = 5000; c.readTimeout = 120_000
            c.setFixedLengthStreamingMode(body.size)
            if (sha != null) c.setRequestProperty("X-Sha256", sha)
            c.outputStream.use { it.write(body) }
            result(c, true)
        } catch (e: Exception) { TransportResult(-1, 0, "") } finally { c.disconnect() }
    }
}

/** A key-value memory that survives restarts (SharedPreferences in the app). Holds file hashes (so 20 GB is not hashed twice) and which files the Mac verified. */
interface KeyValueStore { fun get(k: String): String?; fun put(k: String, v: String) }

class PrefsStore(ctx: Context, name: String = "vs_files") : KeyValueStore {
    private val p = ctx.getSharedPreferences(name, Context.MODE_PRIVATE)
    override fun get(k: String): String? = p.getString(k, null)
    override fun put(k: String, v: String) { p.edit().putString(k, v).apply() }
}

fun fileKey(id: Long, name: String, size: Long) = "$id|$name|$size"

class MediaFileSource(private val ctx: Context, private val file: SavedFile, private val store: KeyValueStore) : FileSource {
    private val uri: Uri = android.content.ContentUris.withAppendedId(android.provider.MediaStore.Video.Media.EXTERNAL_CONTENT_URI, file.id)
    override fun size() = file.sizeBytes

    override fun read(offset: Long, max: Int): ByteArray {
        ctx.contentResolver.openFileDescriptor(uri, "r")?.use { pfd: ParcelFileDescriptor ->
            FileInputStream(pfd.fileDescriptor).use { fin ->
                fin.channel.position(offset)
                val buf = ByteArray(max); var n = 0
                while (n < max) { val r = fin.read(buf, n, max - n); if (r < 0) break; n += r }
                return buf.copyOf(n)
            }
        }
        return ByteArray(0)
    }

    override fun sha256(): String {
        val key = "sha|" + fileKey(file.id, file.name, file.sizeBytes)
        store.get(key)?.let { return it }
        val md = MessageDigest.getInstance("SHA-256")
        ctx.contentResolver.openInputStream(uri)?.use { s ->
            val buf = ByteArray(1 shl 20)
            while (true) { val n = s.read(buf); if (n < 0) break; md.update(buf, 0, n) }
        }
        return md.digest().joinToString("") { "%02x".format(it) }.also { store.put(key, it) }
    }
}

/**
 * Runs the Pi's collect state: one upload thread, one file at a time. The same token offered again is ignored while it runs; a new
 * token (the Pi moved on) replaces it. When the helper says verified we remember the hash, which is what later allows the delete.
 */
class OffloadManager(private val ctx: Context, private val store: KeyValueStore, private val gate: () -> Boolean,
                     private val transport: UploadTransport = HttpUploadTransport()) {
    @Volatile private var token: String? = null
    @Volatile private var thread: Thread? = null
    @Volatile private var info: UploadInfo? = null
    @Volatile private var stopFlag = false

    fun uploads(): List<UploadInfo> = listOfNotNull(info)

    fun copiedSha(f: SavedFile): String? = store.get("copied|" + fileKey(f.id, f.name, f.sizeBytes))

    @Synchronized fun offer(items: List<CollectItem>, current: String?) {
        val item = items.firstOrNull()
        if (item == null) { if (info?.state == "sending") stopFlag = true; return }
        when (offerAction(item.token, token, thread?.isAlive == true)) {
            OfferAction.Ignore -> return
            OfferAction.StopOld -> { stopFlag = true; return }
            OfferAction.Start -> {}
        }
        if (!gate()) { info = UploadInfo(item.id, item.name, info?.sent ?: 0, item.size, "waiting"); return }
        token = item.token; stopFlag = false
        thread = Thread({ upload(item, current) }, "offload").also { it.isDaemon = true; it.start() }
    }

    fun stop() { stopFlag = true }

    private fun upload(item: CollectItem, current: String?) {
        val f = RecordingStore.list(ctx).firstOrNull { it.id == item.id && it.name == item.name }
        if (f == null || f.pending || f.name == current || f.sizeBytes != item.size) { info = UploadInfo(item.id, item.name, 0, item.size, "skipped"); return }
        info = UploadInfo(item.id, item.name, 0, item.size, "sending")
        val out = try {
            Uploader.run(item, MediaFileSource(ctx, f, store), transport, { sent -> info = UploadInfo(item.id, item.name, sent, item.size, "sending") }, { stopFlag || !gate() })
        } catch (e: Exception) { Log.w("VSOffload", "upload ${item.name}: ${e.message}"); UploadOutcome.FAILED }
        when (out) {
            UploadOutcome.VERIFIED -> {
                store.get("sha|" + fileKey(f.id, f.name, f.sizeBytes))?.let { store.put("copied|" + fileKey(f.id, f.name, f.sizeBytes), it) }
                info = UploadInfo(item.id, item.name, item.size, item.size, "done")
            }
            UploadOutcome.CANCELLED -> info = UploadInfo(item.id, item.name, info?.sent ?: 0, item.size, "paused")
            UploadOutcome.FAILED -> info = UploadInfo(item.id, item.name, info?.sent ?: 0, item.size, "failed")
        }
        token = null                                                   // a later offer of the same file (a retry) may start again
    }
}
