package org.videostreamer.app

import android.content.ContentUris
import android.content.Context
import android.os.Build
import android.provider.MediaStore
import android.util.Log

/** One of our recordings as MediaStore sees it. */
data class SavedFile(val name: String, val pending: Boolean, val sizeBytes: Long, val durationMs: Long, val id: Long = 0, val modifiedS: Long = 0)

/**
 * Prototype clean-up: the Video Streamer server sends `purge` after a show; every finished recording of ours is deleted, but only one that is
 * confirmed saved (not pending, has bytes and a duration) and never the file being written now.
 */
object RecordingStore {
    fun toPurge(files: List<SavedFile>, current: String?): List<SavedFile> =
        files.filter { it.name.startsWith("VS_") && !it.pending && it.sizeBytes > 0 && it.durationMs > 0 && it.name != current }

    fun list(ctx: Context): List<SavedFile> {
        val out = mutableListOf<SavedFile>()
        val cols = arrayOf(MediaStore.Video.Media._ID, MediaStore.Video.Media.DISPLAY_NAME, MediaStore.Video.Media.IS_PENDING,
            MediaStore.Video.Media.SIZE, MediaStore.Video.Media.DURATION, MediaStore.Video.Media.DATE_ADDED)
        val q = android.os.Bundle().apply {
            putString(android.content.ContentResolver.QUERY_ARG_SQL_SELECTION, "${MediaStore.Video.Media.RELATIVE_PATH} LIKE ?")
            putStringArray(android.content.ContentResolver.QUERY_ARG_SQL_SELECTION_ARGS, arrayOf("DCIM/VideoStreamer%"))
            if (Build.VERSION.SDK_INT >= 30) putInt(MediaStore.QUERY_ARG_MATCH_PENDING, MediaStore.MATCH_INCLUDE)
        }
        try {
            ctx.contentResolver.query(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, cols, q, null)?.use { c ->
                while (c.moveToNext()) out += SavedFile(c.getString(1) ?: "", c.getInt(2) == 1, c.getLong(3), c.getLong(4), c.getLong(0), c.getLong(5))
            }
        } catch (e: Exception) { Log.w("VS", "list recordings: ${e.message}") }
        return out
    }

    /** Deletes what [toPurge] allows. Returns how many files went. */
    fun purge(ctx: Context, current: String?): Int {
        var n = 0
        for (f in toPurge(list(ctx), current)) {
            try {
                n += ctx.contentResolver.delete(ContentUris.withAppendedId(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, f.id), null, null)
            } catch (e: Exception) { Log.w("VS", "purge ${f.name}: ${e.message}") }
        }
        Log.i("VS", "purge: deleted $n recordings")
        return n
    }

    /**
     * Deletes ONE file the iPad named, after every guard in [deleteVerdict] (re-listed fresh, matched by _ID plus name plus size so a
     * MediaStore rename or a reused id never deletes the wrong file). Returns null when deleted, else why not.
     */
    fun deleteOne(ctx: Context, id: Long, name: String, size: Long, current: String?, copiedSha: String?, force: Boolean): String? {
        val f = list(ctx).firstOrNull { it.id == id }
        val why = deleteVerdict(f, name, size, current, copiedSha, force)
        if (why != null) { Log.w("VS", "delete $name refused: $why"); return why }
        return try {
            if (ctx.contentResolver.delete(ContentUris.withAppendedId(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, id), null, null) > 0) null else "not deleted"
        } catch (e: Exception) { Log.w("VS", "delete $name: ${e.message}"); e.message ?: "error" }
    }

    /** A crash or a killed app leaves IS_PENDING=1 rows that Android deletes after about a week: finish them so they stay (the Mac repairs them). */
    fun finishOrphans(ctx: Context, current: String?): Int {
        var n = 0
        for (f in orphanedPending(list(ctx), current)) {
            try {
                val v = android.content.ContentValues().apply { put(MediaStore.Video.Media.IS_PENDING, 0) }
                n += ctx.contentResolver.update(ContentUris.withAppendedId(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, f.id), v, null, null)
            } catch (e: Exception) { Log.w("VS", "finish ${f.name}: ${e.message}") }
        }
        if (n > 0) Log.i("VS", "finished $n unfinished recordings")
        return n
    }
}
