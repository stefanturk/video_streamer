package org.videostreamer.app.stream

import java.io.ByteArrayOutputStream

/**
 * Minimal MPEG-TS muxer, one H.264 video stream, no audio. PAT/PMT before every keyframe, a PCR on the first packet
 * of every frame, an AUD before every access unit, random-access flag on keyframes.
 */
class TsMuxer {
    private val cc = IntArray(0x2000)
    private var firstPtsUs = -1L

    fun pat(): ByteArray = psi(PID_PAT, byteArrayOf(
        0x00, 0xB0.toByte(), 0x0D, 0x00, 0x01, 0xC1.toByte(), 0x00, 0x00,
        0x00, 0x01, (0xE0 or (PID_PMT shr 8)).toByte(), (PID_PMT and 0xFF).toByte()))

    fun pmt(): ByteArray = psi(PID_PMT, byteArrayOf(
        0x02, 0xB0.toByte(), 0x12, 0x00, 0x01, 0xC1.toByte(), 0x00, 0x00,
        (0xE0 or (PID_VIDEO shr 8)).toByte(), (PID_VIDEO and 0xFF).toByte(), 0xF0.toByte(), 0x00,
        0x1B, (0xE0 or (PID_VIDEO shr 8)).toByte(), (PID_VIDEO and 0xFF).toByte(), 0xF0.toByte(), 0x00))

    /** All TS packets for one access unit (188-byte multiples). */
    fun packetize(frame: EncodedFrame): ByteArray {
        if (firstPtsUs < 0) firstPtsUs = frame.ptsUs
        val rel = (frame.ptsUs - firstPtsUs) * 9 / 100          // 90 kHz, starts at 0
        val pts = (rel + PTS_OFFSET) and MASK33
        val out = ByteArrayOutputStream()
        if (frame.isKeyframe) { out.write(pat()); out.write(pmt()) }
        val es = AUD + frame.data
        val pes = ByteArray(14 + es.size)
        byteArrayOf(0, 0, 1, 0xE0.toByte(), 0, 0, 0x80.toByte(), 0x80.toByte(), 5).copyInto(pes)
        pes[9] = (0x21 or (((pts shr 30) and 7).toInt() shl 1)).toByte()
        pes[10] = ((pts shr 22) and 0xFF).toByte()
        pes[11] = ((((pts shr 15) and 0x7F).toInt() shl 1) or 1).toByte()
        pes[12] = ((pts shr 7) and 0xFF).toByte()
        pes[13] = (((pts and 0x7F).toInt() shl 1) or 1).toByte()
        es.copyInto(pes, 14)
        var off = 0; var first = true
        while (off < pes.size) {
            off += tsPacket(out, PID_VIDEO, first, pes, off, if (first) rel and MASK33 else null, first && frame.isKeyframe)
            first = false
        }
        return out.toByteArray()
    }

    private fun psi(pid: Int, section: ByteArray): ByteArray {
        val crc = crc32Mpeg2(section)
        val body = section + byteArrayOf((crc ushr 24).toByte(), (crc ushr 16).toByte(), (crc ushr 8).toByte(), crc.toByte())
        val p = ByteArray(188) { 0xFF.toByte() }
        p[0] = 0x47; p[1] = (0x40 or (pid shr 8)).toByte(); p[2] = (pid and 0xFF).toByte()
        p[3] = (0x10 or (cc[pid]++ and 15)).toByte()
        p[4] = 0                                   // pointer_field
        body.copyInto(p, 5)
        return p
    }

    /** Writes one packet; returns how many payload bytes it consumed. */
    private fun tsPacket(out: ByteArrayOutputStream, pid: Int, pusi: Boolean, payload: ByteArray, off: Int, pcr: Long?, randomAccess: Boolean): Int {
        val afBase = if (pcr != null) 8 else 0
        val avail = 184 - afBase
        val n = minOf(avail, payload.size - off)
        val stuff = avail - n
        val afTotal = afBase + stuff
        val p = ByteArray(188) { 0xFF.toByte() }
        p[0] = 0x47
        p[1] = ((if (pusi) 0x40 else 0) or (pid shr 8)).toByte(); p[2] = (pid and 0xFF).toByte()
        p[3] = (((if (afTotal > 0) 3 else 1) shl 4) or (cc[pid]++ and 15)).toByte()
        var pos = 4
        if (afTotal > 0) {
            p[pos++] = (afTotal - 1).toByte()
            if (afTotal - 1 > 0) {
                p[pos++] = ((if (randomAccess) 0x40 else 0) or (if (pcr != null) 0x10 else 0)).toByte()
                if (pcr != null) {
                    p[pos++] = (pcr shr 25).toByte(); p[pos++] = (pcr shr 17).toByte()
                    p[pos++] = (pcr shr 9).toByte(); p[pos++] = (pcr shr 1).toByte()
                    p[pos++] = (((pcr and 1).toInt() shl 7) or 0x7E).toByte(); p[pos++] = 0
                }
            }
            pos = 4 + afTotal                       // rest of the adaptation field stays 0xFF (stuffing)
        }
        payload.copyInto(p, pos, off, off + n)
        out.write(p)
        return n
    }

    companion object {
        const val PID_PAT = 0
        const val PID_PMT = 0x1000
        const val PID_VIDEO = 0x100
        private const val PTS_OFFSET = 18_000L           // PTS runs 200 ms ahead of PCR
        private const val MASK33 = 0x1FFFFFFFFL
        private val AUD = byteArrayOf(0, 0, 0, 1, 0x09, 0xF0.toByte())

        /** MPEG-2 CRC32 (poly 0x04C11DB7, init 0xFFFFFFFF, no reflection, no final xor). */
        fun crc32Mpeg2(data: ByteArray): Int {
            var crc = -1
            for (b in data) {
                crc = crc xor ((b.toInt() and 0xFF) shl 24)
                repeat(8) { crc = if (crc < 0) (crc shl 1) xor 0x04C11DB7 else crc shl 1 }
            }
            return crc
        }
    }
}

/** SRT live mode carries up to 1316 bytes (7 TS packets) per message. */
object TsChunker {
    fun chunk(ts: ByteArray, maxSize: Int = 1316): List<ByteArray> =
        (ts.indices step maxSize).map { ts.copyOfRange(it, minOf(it + maxSize, ts.size)) }
}
