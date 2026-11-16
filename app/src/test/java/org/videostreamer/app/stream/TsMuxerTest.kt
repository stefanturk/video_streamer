package org.videostreamer.app.stream

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class TsMuxerTest {
    private class Pkt(val pid: Int, val pusi: Boolean, val cc: Int, val hasPcr: Boolean, val pcr: Long, val randomAccess: Boolean, val payload: ByteArray)

    private fun parse(ts: ByteArray): List<Pkt> {
        assertEquals("length multiple of 188", 0, ts.size % 188)
        return (0 until ts.size / 188).map { i ->
            val p = ts.copyOfRange(i * 188, i * 188 + 188)
            assertEquals("sync byte", 0x47, p[0].toInt() and 0xFF)
            val pusi = (p[1].toInt() and 0x40) != 0
            val pid = ((p[1].toInt() and 0x1F) shl 8) or (p[2].toInt() and 0xFF)
            val afc = (p[3].toInt() shr 4) and 3
            val cc = p[3].toInt() and 0x0F
            var off = 4; var pcr = -1L; var ra = false; var hasPcr = false
            if (afc and 2 != 0) {
                val len = p[4].toInt() and 0xFF
                if (len > 0) {
                    val flags = p[5].toInt() and 0xFF
                    ra = flags and 0x40 != 0
                    if (flags and 0x10 != 0) {
                        hasPcr = true
                        pcr = ((p[6].toLong() and 0xFF) shl 25) or ((p[7].toLong() and 0xFF) shl 17) or
                              ((p[8].toLong() and 0xFF) shl 9) or ((p[9].toLong() and 0xFF) shl 1) or ((p[10].toLong() and 0xFF) shr 7)
                    }
                }
                off = 5 + len
            }
            Pkt(pid, pusi, cc, hasPcr, pcr, ra, if (afc and 1 != 0) p.copyOfRange(off, 188) else ByteArray(0))
        }
    }

    private fun ptsOf(pes: ByteArray): Long {
        assertEquals(listOf(0, 0, 1, 0xE0), pes.take(4).map { it.toInt() and 0xFF })
        val b = pes.copyOfRange(9, 14).map { it.toLong() and 0xFF }
        return ((b[0] shr 1) and 7 shl 30) or (b[1] shl 22) or ((b[2] shr 1) shl 15) or (b[3] shl 7) or (b[4] shr 1)
    }

    private fun frame(ptsUs: Long, key: Boolean, size: Int = 500) =
        EncodedFrame(ByteArray(size) { 0x55 }, ptsUs, key)

    @Test fun everyPacketIs188BytesWithSyncByte() {
        val ts = TsMuxer().packetize(frame(1_000_000, true, 3000))
        assertTrue(parse(ts).isNotEmpty())
    }

    @Test fun keyframePrecededByPatAndPmt() {
        val pk = parse(TsMuxer().packetize(frame(1_000_000, true)))
        assertEquals(listOf(0, 0x1000, 0x100), pk.take(3).map { it.pid })
        assertTrue(pk[2].pusi)
    }

    @Test fun nonKeyframeHasNoPatPmt() {
        val m = TsMuxer(); m.packetize(frame(1_000_000, true))
        val pk = parse(m.packetize(frame(1_033_333, false)))
        assertTrue(pk.all { it.pid == 0x100 })
    }

    @Test fun ptsIsMonotonicAndPcrStartsAtZero() {
        val m = TsMuxer(); val ptss = mutableListOf<Long>(); val pcrs = mutableListOf<Long>()
        for (i in 0 until 3) {
            val pk = parse(m.packetize(frame(1_000_000 + i * 33_333L, i == 0)))
            val first = pk.first { it.pid == 0x100 && it.pusi }
            ptss += ptsOf(first.payload); pcrs += first.pcr
        }
        assertEquals(0L, pcrs[0])
        assertTrue(ptss[0] < ptss[1] && ptss[1] < ptss[2])
        assertTrue("PTS not before PCR", ptss[0] >= pcrs[0])
    }

    @Test fun pcrPresentOnEveryFrame() {
        val m = TsMuxer()
        for (i in 0 until 5) {
            val pk = parse(m.packetize(frame(1_000_000 + i * 33_333L, i == 0)))
            assertTrue("frame $i has PCR", pk.first { it.pid == 0x100 && it.pusi }.hasPcr)
        }
    }

    @Test fun keyframeHasRandomAccessIndicator() {
        val m = TsMuxer()
        assertTrue(parse(m.packetize(frame(1_000_000, true))).first { it.pid == 0x100 && it.pusi }.randomAccess)
        assertTrue(!parse(m.packetize(frame(1_033_333, false))).first { it.pid == 0x100 && it.pusi }.randomAccess)
    }

    @Test fun eachFrameStartsWithAud() {
        val pk = parse(TsMuxer().packetize(frame(1_000_000, true)))
        val pes = pk.first { it.pid == 0x100 && it.pusi }.payload
        assertEquals(listOf(0, 0, 0, 1, 9), pes.copyOfRange(14, 19).map { it.toInt() and 0xFF })
    }

    @Test fun continuityCountersAreSeparatePerPidAndWrap() {
        val m = TsMuxer(); val all = mutableListOf<Pkt>()
        for (i in 0 until 12) all += parse(m.packetize(frame(1_000_000 + i * 33_333L, i % 6 == 0, 1000)))
        val video = all.filter { it.pid == 0x100 }.map { it.cc }
        video.zipWithNext().forEach { (a, b) -> assertEquals((a + 1) and 15, b) }
        val pat = all.filter { it.pid == 0 }.map { it.cc }
        pat.zipWithNext().forEach { (a, b) -> assertEquals((a + 1) and 15, b) }
    }

    @Test fun patCrcIsValid() {
        val pat = TsMuxer().pat()
        val section = pat.copyOfRange(5, 5 + 3 + 13)       // after pointer_field: header(3) + section_length(13)
        assertEquals(0, TsMuxer.crc32Mpeg2(section))        // CRC over the whole section incl. its CRC is 0
    }

    @Test fun chunksAreAtMost1316BytesAndWholePackets() {
        val ts = TsMuxer().packetize(frame(1_000_000, true, 9000))
        val chunks = TsChunker.chunk(ts)
        assertTrue(chunks.all { it.size <= 1316 && it.size % 188 == 0 })
        assertTrue(chunks.dropLast(1).all { it.size == 1316 })
        assertEquals(ts.size, chunks.sumOf { it.size })
    }
}
