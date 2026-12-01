package org.videostreamer.app.stream

/**
 * The encoder settings that ask for frames to come out as soon as they are encoded (2026-11-30). Standard Android keys for every
 * encoder: "latency" = 1 frame (MediaFormat.KEY_LATENCY) and "priority" = 0, real time (KEY_PRIORITY). Qualcomm encoders (the moto)
 * also get their own low-latency switch. Encoders that do not know a key ignore it; one that refuses to configure with them falls
 * back to the plain settings (StreamEncoder), so the stream never breaks because of this.
 */
object LowLatency {
    fun extraKeys(codecName: String): Map<String, Int> {
        val k = linkedMapOf("latency" to 1, "priority" to 0)
        val n = codecName.lowercase()
        if (n.startsWith("c2.qti") || n.startsWith("omx.qcom")) k["vendor.qti-ext-enc-low-latency.enable"] = 1
        return k
    }
}
