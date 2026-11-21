package org.videostreamer.app.hub

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.videostreamer.app.KeyValueStore

class HubTest {
    class MemStore : KeyValueStore {
        val m = HashMap<String, String>()
        override fun get(k: String): String? = m[k]
        override fun put(k: String, v: String) { m[k] = v }
    }

    private var t = 1_000_000L
    private val store = MemStore()
    private fun hub(s: KeyValueStore = store, max: Int = 16) = Hub(s, { t }, max)

    /** What a 0.27 phone sends (StatusReport.toJson), trimmed to what matters here. */
    private fun phone(id: String, model: String = "Pixel 8a", recording: Boolean = false, follows: Boolean = true, vararg kv: Pair<String, Any>) =
        JSONObject().put("id", id).put("model", model).put("app", "0.27").put("battery_pct", 80).put("charging", false)
            .put("free_gb", 50.0).put("storage_minutes_left", 200).put("recording", recording).put("thermal", 0)
            .apply { if (follows) put("follows_record", true); for ((k, v) in kv) put(k, v) }

    private fun cmds(reply: JSONObject) = (0 until reply.getJSONArray("commands").length()).map { reply.getJSONArray("commands").getJSONObject(it).getString("cmd") }

    @Test fun aReplyCarriesTheShowAsTheRecordStateAndNeverAStream() {
        val h = hub()
        val r = h.report(phone("a"))
        assertTrue(r.getBoolean("ok")); assertFalse(r.getBoolean("record")); assertFalse(r.getBoolean("stream")); assertFalse(r.getBoolean("live"))
        assertEquals(30, r.getInt("snapshot_every")); assertEquals(0, r.getJSONArray("collect").length())
        assertEquals("logo", r.getString("mode")); assertTrue(r.has("addresses"))
        h.setShow(true)
        val on = h.report(phone("a"))
        assertTrue(on.getBoolean("record")); assertEquals("record", on.getString("mode"))
    }

    @Test fun startLevelsEveryPhoneOnceAndStopSendsRecStopForOldApps() {
        val h = hub()
        h.report(phone("a")); h.report(phone("b", follows = false))
        h.setShow(true)
        assertEquals(listOf("level"), cmds(h.report(phone("a"))))
        assertEquals(emptyList<String>(), cmds(h.report(phone("a"))))
        h.setShow(false)
        val off = h.report(phone("a", recording = true))
        assertFalse(off.getBoolean("record")); assertEquals(listOf("rec_stop"), cmds(off))
        assertTrue(cmds(h.report(phone("b"))).contains("rec_stop"))
    }

    @Test fun anOldAppThatIsNotRecordingDuringTheShowIsToldToStartAtMostEvery5s() {
        val h = hub(); h.setShow(true)
        assertTrue(cmds(h.report(phone("old", follows = false))).contains("rec_start"))
        assertFalse(cmds(h.report(phone("old", follows = false))).contains("rec_start"))
        t += 5_000
        assertTrue(cmds(h.report(phone("old", follows = false))).contains("rec_start"))
        assertFalse(cmds(h.report(phone("new"))).contains("rec_start"))       // a 0.17+ app follows `record` instead
    }

    @Test fun commandsQueueAndAreHandedOverOnce() {
        val h = hub(); h.report(phone("a"))
        h.queue("a", JSONObject().put("cmd", "snapshot"))
        assertEquals(listOf("snapshot"), cmds(h.report(phone("a"))))
        assertEquals(emptyList<String>(), cmds(h.report(phone("a"))))
        repeat(30) { h.queue("a", JSONObject().put("cmd", "keyframe")) }
        assertEquals(20, cmds(h.report(phone("a"))).size)                       // capped like the Pi's queue
    }

    @Test fun atMost16PhonesKnownOnesKeepWorking() {
        val h = hub(max = 2)
        h.report(phone("a")); h.report(phone("b"))
        val full = h.report(phone("c"))
        assertFalse(full.getBoolean("ok")); assertTrue(full.getBoolean("full")); assertFalse(full.has("record"))   // never tells a stranger to stop
        assertTrue(h.report(phone("a")).getBoolean("ok"))
        assertEquals(2, h.view().tiles.size)
    }

    @Test fun aReportWithoutAnIdIsRefused() {
        try { hub().report(JSONObject().put("model", "x")); throw AssertionError("expected a refusal") } catch (e: IllegalArgumentException) {}
    }

    @Test fun photosAreRememberedForKnownPhones() {
        val h = hub(max = 1)
        h.report(phone("a"))
        assertTrue(h.putSnapshot("a", byteArrayOf(-1, -40, 1)))
        assertEquals(3, h.snapshot("a")!!.first.size)
        assertFalse(h.putSnapshot("stranger", byteArrayOf(-1, -40)))           // full: no photo for an id that has no place
        assertNull(h.snapshot("nobody"))
        t += 4_000
        assertEquals(4.0, h.view().tiles[0].snapshotAgeS!!, 0.01)
    }

    @Test fun photosComeEverySecondWhileSomeoneWatches() {
        val h = hub(); h.report(phone("a"))
        assertEquals(30, h.snapshotEvery())
        h.viewerSeen()
        assertEquals(1, h.report(phone("a")).getInt("snapshot_every"))
        t += 6_000; assertEquals(1, h.snapshotEvery())
        t += 1; assertEquals(30, h.snapshotEvery())
    }

    @Test fun theViewShowsEachPhonesStatus() {
        val h = hub(); h.setShow(true)
        h.report(phone("a", recording = true, kv = arrayOf("rec_seconds" to 65, "battery_pct" to 9)))
        h.report(phone("b", model = "Pixel 7"))
        t += 20_000
        h.report(phone("b", model = "Pixel 7"))
        val v = h.view()
        assertEquals(listOf("a", "b"), v.tiles.map { it.id })                   // first seen first
        val a = v.tiles[0]
        assertTrue(a.recording); assertEquals(9, a.batteryPct); assertTrue(a.offline); assertEquals(65, a.recSeconds)
        assertEquals(listOf("contact"), a.alerts.map { it.kind })
        val b = v.tiles[1]
        assertFalse(b.offline); assertEquals("Pixel 7", b.name); assertEquals(listOf("recording"), b.alerts.map { it.kind })
        assertEquals(1, v.connected); assertTrue(v.show)
    }

    @Test fun twoPhonesOfTheSameModelGetTellApartNames() {
        val h = hub()
        h.report(phone("pixel-8a-1111")); h.report(phone("pixel-8a-2222")); h.report(phone("p7", model = "Pixel 7"))
        assertEquals(listOf("Pixel 8a 1111", "Pixel 8a 2222", "Pixel 7"), h.view().tiles.map { it.name })
    }

    @Test fun needsAttentionAsksToPlugInAndWarnsOfLowStorageWithoutACopyButton() {
        val h = hub()
        h.report(phone("a", kv = arrayOf("battery_pct" to 20)))
        h.report(phone("b", kv = arrayOf("free_gb" to 1.0)))
        val n = h.view().needs
        assertEquals(listOf("a" to "charge", "b" to "storage"), n.map { it.id to it.need.kind })
        assertTrue(n.all { it.need.action == null })
    }

    @Test fun theShowSurvivesARestartSoPhonesAreNeverStoppedByAccident() {
        hub().setShow(true)
        val again = hub()
        assertTrue(again.show)
        assertTrue(again.report(phone("a")).getBoolean("record"))
    }

    @Test fun phonesHeardBeforeButNotNowAreListedAsMissing() {
        val first = hub(); first.report(phone("a", model = "Pixel 7")); first.report(phone("b", model = "Galaxy S23"))
        val h = hub()
        assertEquals(listOf("Pixel 7", "Galaxy S23"), h.view().missing)
        h.report(phone("a", model = "Pixel 7"))
        assertEquals(listOf("Galaxy S23"), h.view().missing)
        h.forgetMissing()
        assertEquals(emptyList<String>(), h.view().missing)
        assertEquals(emptyList<String>(), hub().view().missing.filter { it == "Galaxy S23" })
    }

    @Test fun anOfflinePhoneCanBeForgotten() {
        val h = hub(); h.report(phone("a"))
        assertFalse(h.forget("a"))                                              // still calling in
        t += 16_000
        assertTrue(h.forget("a")); assertEquals(0, h.view().tiles.size)
    }

    @Test fun stateJsonHasTheFieldsTheTilesNeed() {
        val h = hub(); h.report(phone("a", recording = true)); h.viewerSeen()
        val s = h.stateJson()
        val a = s.getJSONArray("angles").getJSONObject(0)
        for (k in listOf("id", "name", "battery_pct", "charging", "recording", "free_gb", "offline", "snapshot_age", "alerts", "files_n"))
            assertTrue("missing $k", a.has(k))
        for (k in listOf("show", "mode", "server_time", "needs", "missing", "connected")) assertTrue("missing $k", s.has(k))
    }

    @Test fun aLongPollAnswersAtOnceWhenTheShowChangedSinceTheLastAnswer() {
        val h = hub()
        h.poll(phone("a"), 0)
        h.setShow(true)
        val t0 = System.nanoTime()
        assertTrue(h.poll(phone("a"), 5_000).getBoolean("record"))
        assertTrue((System.nanoTime() - t0) / 1_000_000 < 1_000)
    }

    @Test fun aLongPollWaitsWhenNothingChangedAndWakesOnStart() {
        val h = hub()
        h.poll(phone("a"), 0)
        Thread { Thread.sleep(300); h.setShow(true) }.start()
        val t0 = System.nanoTime()
        val r = h.poll(phone("a"), 10_000)
        val ms = (System.nanoTime() - t0) / 1_000_000
        assertTrue(r.getBoolean("record")); assertTrue("took $ms ms", ms in 250..1_500)
    }

    @Test fun aLongPollGivesUpAfterTheWait() {
        val h = hub(); h.poll(phone("a"), 0)
        val t0 = System.nanoTime()
        assertFalse(h.poll(phone("a"), 300).getBoolean("record"))
        assertTrue((System.nanoTime() - t0) / 1_000_000 >= 250)
    }

    @Test fun localAddressesBecomeBaseUrlsOnTheHubPort() {
        assertEquals(listOf("http://192.168.43.1:9200", "http://10.20.30.1:9200"),
            hubAddresses(listOf("127.0.0.1", "192.168.43.1", "fe80::1", "10.20.30.1", "100.64.3.4", "8.8.8.8"), 9200))
    }
}
