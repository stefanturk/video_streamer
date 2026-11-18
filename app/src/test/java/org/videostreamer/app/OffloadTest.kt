package org.videostreamer.app

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OffloadTest {
    private fun sf(id: Long, name: String, size: Long = 5_000_000_000, pending: Boolean = false, dur: Long = 60_000) =
        SavedFile(name, pending, size, dur, id, 1_700_000_000)

    // --- the reply: collect is state, delete is a one-shot with string fields -----------------------------------------------
    @Test fun parsesCollectState() {
        val r = parseReply("""{"stream":false,"collect":[{"id":41,"name":"VS_1.mp4","size":123,"url":"http://10.0.0.5:9300/put/abc","token":"abc"}]}""")!!
        assertEquals(listOf(CollectItem(41, "VS_1.mp4", 123, "http://10.0.0.5:9300/put/abc", "abc")), r.collect)
    }

    @Test fun anOldServerSendsNoCollectAndTheAppDoesNothing() {
        assertNull(parseReply("""{"stream":false}""")!!.collect)
        assertEquals(emptyList<CollectItem>(), parseReply("""{"collect":[]}""")!!.collect)
    }

    @Test fun junkCollectEntriesAreSkipped() {
        val r = parseReply("""{"collect":[{"id":"x"},{"id":1,"name":"a","size":-5,"url":"u","token":"t"},{"id":2,"name":"b","size":9,"url":"ftp://x/y","token":"t"},{"id":3,"name":"c","size":9,"url":"http://h:1/p","token":"t"}]}""")!!
        assertEquals(listOf(3L), r.collect!!.map { it.id })
    }

    @Test fun parsesTheDeleteCommandsStringFields() {
        val c = parseReply("""{"commands":[{"cmd":"delete","id":"41","name":"VS_1.mp4","size":"123","force":"0"}]}""")!!.commands.single()
        assertEquals("delete", c.cmd); assertEquals("41", c.id); assertEquals("VS_1.mp4", c.name); assertEquals("123", c.size); assertEquals("0", c.force)
    }

    // --- the report -----------------------------------------------------------------------------------------------------------------
    @Test fun reportListsOnlyOurFilesNewestFirstCappedAndMarksPending() {
        val files = (1L..300L).map { sf(it, "VS_$it.mp4") } + sf(999, "PXL_1.mp4") + sf(1000, "VS_empty.mp4", size = 0) + sf(1001, "VS_now.mp4", pending = true)
        val out = reportableFiles(files, current = "VS_now.mp4") { null }
        assertEquals(MAX_REPORTED_FILES, out.size)
        assertEquals(1001L, out.first().id); assertTrue(out.first().pending)                       // the one being written is listed, flagged
        assertFalse(out.any { it.name == "PXL_1.mp4" || it.name == "VS_empty.mp4" })
        assertEquals(out.map { it.id }, out.map { it.id }.sortedDescending())
    }

    @Test fun theFileBeingWrittenIsPendingEvenIfMediaStoreSaysOtherwise() {
        assertTrue(reportableFiles(listOf(sf(1, "VS_a.mp4")), current = "VS_a.mp4") { null }.single().pending)
    }

    @Test fun statusJsonCarriesFilesAndUploads() {
        val j = JSONObject(testReport(files = listOf(FileInfo(41, "VS_1.mp4", 123, 1700000000, "a".repeat(64), false)),
            uploads = listOf(UploadInfo(41, "VS_1.mp4", 10, 123, "sending"))).toJson())
        assertEquals(41, j.getJSONArray("files").getJSONObject(0).getInt("id"))
        assertEquals("a".repeat(64), j.getJSONArray("files").getJSONObject(0).getString("sha"))
        assertEquals("sending", j.getJSONArray("uploads").getJSONObject(0).getString("state"))
    }

    @Test fun aFileWithoutAHashLeavesTheFieldOut() {
        val f = JSONObject(testReport(files = listOf(FileInfo(1, "VS_1.mp4", 5, 1, null, true))).toJson()).getJSONArray("files").getJSONObject(0)
        assertFalse(f.has("sha")); assertTrue(f.getBoolean("pending"))
    }

    private fun testReport(files: List<FileInfo> = emptyList(), uploads: List<UploadInfo> = emptyList()) = StatusReport(
        "p", "Pixel", "0.21", 80, false, null, null, 0, 40.0, 100, null, null, false, 0, false, false, 1f, null, "landscape", null,
        files = files, uploads = uploads)

    // --- when a phone may upload ------------------------------------------------------------------------------------------------------
    @Test fun uploadRules() {
        assertTrue(uploadAllowed(thermal = 0, streaming = false))                      // no battery gate: it resumes, and stops safely at 1%
        assertFalse(uploadAllowed(thermal = 3, streaming = false))                     // too hot
        assertFalse(uploadAllowed(thermal = 0, streaming = true))                      // a stream for the show comes first
    }

    // --- the resumable uploader ------------------------------------------------------------------------------------------------------
    private class FakeSource(val data: ByteArray) : FileSource {
        override fun size() = data.size.toLong()
        override fun read(offset: Long, max: Int) = data.copyOfRange(offset.toInt(), minOf(data.size, offset.toInt() + max))
        override fun sha256() = "sha-of-all"
    }

    private class FakeHelper(val size: Long, var have: Long = 0, val verifiedState: String = "open") : UploadTransport {
        val puts = mutableListOf<Triple<Long, Int, String?>>()
        var failNextPutWith: TransportResult? = null
        override fun head(url: String) = TransportResult(200, have, verifiedState)
        override fun put(url: String, offset: Long, body: ByteArray, sha: String?): TransportResult {
            failNextPutWith?.let { failNextPutWith = null; return it }
            puts += Triple(offset, body.size, sha)
            if (offset > have) return TransportResult(409, have, "open")
            have = offset + body.size
            return if (have == size) TransportResult(200, have, "verified") else TransportResult(200, have, "partial")
        }
    }

    private val item = CollectItem(1, "VS_1.mp4", 100, "http://h:1/put/t", "t")

    @Test fun sendsInPiecesWithTheHashOnlyOnTheLast() {
        val h = FakeHelper(100); val src = FakeSource(ByteArray(100) { it.toByte() })
        assertEquals(UploadOutcome.VERIFIED, Uploader.run(item, src, h, {}, { false }, chunk = 40))
        assertEquals(listOf(Triple(0L, 40, null), Triple(40L, 40, null), Triple(80L, 20, "sha-of-all")), h.puts)
    }

    @Test fun resumesFromWhatTheHelperAlreadyHas() {
        val h = FakeHelper(100, have = 60); val src = FakeSource(ByteArray(100))
        assertEquals(UploadOutcome.VERIFIED, Uploader.run(item, src, h, {}, { false }, chunk = 40))
        assertEquals(listOf(Triple(60L, 40, "sha-of-all")), h.puts)
    }

    @Test fun aFileTheHelperAlreadyVerifiedIsDoneWithoutSendingAnything() {
        val h = FakeHelper(100, have = 100, verifiedState = "verified")
        assertEquals(UploadOutcome.VERIFIED, Uploader.run(item, FakeSource(ByteArray(100)), h, {}, { false }))
        assertTrue(h.puts.isEmpty())
    }

    @Test fun aGapAnswerMovesToWhatTheHelperHas() {
        val h = FakeHelper(100, have = 0); h.failNextPutWith = TransportResult(409, 20, "open"); h.have = 20
        assertEquals(UploadOutcome.VERIFIED, Uploader.run(item, FakeSource(ByteArray(100)), h, {}, { false }, chunk = 100))
        assertEquals(20L, h.puts.first().first)
    }

    @Test fun aHashMismatchStartsOverOnceThenGivesUp() {
        val h = FakeHelper(100); h.failNextPutWith = TransportResult(422, 0, "open")
        assertEquals(UploadOutcome.VERIFIED, Uploader.run(item, FakeSource(ByteArray(100)), h, {}, { false }, chunk = 100))
        val bad = object : UploadTransport {
            override fun head(url: String) = TransportResult(200, 0, "open")
            override fun put(url: String, offset: Long, body: ByteArray, sha: String?) = TransportResult(422, 0, "open")
        }
        assertEquals(UploadOutcome.FAILED, Uploader.run(item, FakeSource(ByteArray(100)), bad, {}, { false }, chunk = 100))
    }

    @Test fun serverErrorsAndNoRoomFailWithoutLooping() {
        val noRoom = object : UploadTransport {
            override fun head(url: String) = TransportResult(404, 0, "")
            override fun put(url: String, offset: Long, body: ByteArray, sha: String?) = TransportResult(500, 0, "")
        }
        assertEquals(UploadOutcome.FAILED, Uploader.run(item, FakeSource(ByteArray(100)), noRoom, {}, { false }))
    }

    @Test fun aSizeThatChangedSinceTheAnnouncementIsNotSent() {
        assertEquals(UploadOutcome.FAILED, Uploader.run(item, FakeSource(ByteArray(99)), FakeHelper(100), {}, { false }))
    }

    @Test fun cancellingStopsBetweenPieces() {
        val h = FakeHelper(100); var n = 0
        assertEquals(UploadOutcome.CANCELLED, Uploader.run(item, FakeSource(ByteArray(100)), h, {}, { n++ >= 1 }, chunk = 40))
        assertEquals(1, h.puts.size)
    }

    @Test fun progressIsReported() {
        val seen = mutableListOf<Long>()
        Uploader.run(item, FakeSource(ByteArray(100)), FakeHelper(100), { seen += it }, { false }, chunk = 40)
        assertEquals(listOf(40L, 80L, 100L), seen)
    }

    // --- deleting ------------------------------------------------------------------------------------------------------------------------
    @Test fun deletesOnlyAVerifiedUntouchedFinishedFile() {
        val f = sf(41, "VS_1.mp4")
        assertNull(deleteVerdict(f, "VS_1.mp4", 5_000_000_000, current = null, copiedSha = "abc", force = false))
        assertEquals("not verified on this phone", deleteVerdict(f, "VS_1.mp4", 5_000_000_000, null, null, false))
        assertNull(deleteVerdict(f, "VS_1.mp4", 5_000_000_000, null, null, force = true))           // forced: the iPad asked twice, with the PIN
    }

    @Test fun neverDeletesAChangedGonePendingOrRecordingFile() {
        assertEquals("gone", deleteVerdict(null, "VS_1.mp4", 1, null, "abc", true))
        assertEquals("changed", deleteVerdict(sf(41, "VS_1 (1).mp4"), "VS_1.mp4", 5_000_000_000, null, "abc", true))   // MediaStore renamed it
        assertEquals("changed", deleteVerdict(sf(41, "VS_1.mp4", size = 7), "VS_1.mp4", 5_000_000_000, null, "abc", true))
        assertEquals("still being written", deleteVerdict(sf(41, "VS_1.mp4", pending = true), "VS_1.mp4", 5_000_000_000, null, "abc", true))
        assertEquals("recording now", deleteVerdict(sf(41, "VS_1.mp4"), "VS_1.mp4", 5_000_000_000, "VS_1.mp4", "abc", true))
    }

    // --- unfinished files left by a crash ---------------------------------------------------------------------------------------
    @Test fun onlyOrphanedPendingFilesAreFinishedNotTheCurrentOne() {
        val files = listOf(sf(1, "VS_old.mp4", pending = true), sf(2, "VS_cur.mp4", pending = true), sf(3, "VS_ok.mp4"), sf(4, "PXL.mp4", pending = true))
        assertEquals(listOf(1L), orphanedPending(files, current = "VS_cur.mp4").map { it.id })
        assertEquals(listOf(1L, 2L), orphanedPending(files, current = null).map { it.id })
    }

    @Test fun aNewTokenWhileAnUploadRunsStopsTheOldOneInsteadOfStartingASecond() {
        assertEquals(OfferAction.Start, offerAction("t1", null, alive = false))
        assertEquals(OfferAction.Ignore, offerAction("t1", "t1", alive = true))
        assertEquals(OfferAction.StopOld, offerAction("t2", "t1", alive = true))         // the destination changed: one writer at a time
        assertEquals(OfferAction.Start, offerAction("t2", "t1", alive = false))
    }
}
