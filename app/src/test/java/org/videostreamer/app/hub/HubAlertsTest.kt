package org.videostreamer.app.hub

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The same alerts and wording as vsapp/registry.py alerts_for / needs_for (the iPad's), so both control rooms say the same thing. */
class HubAlertsTest {
    private fun r(vararg kv: Pair<String, Any?>): PhoneReport {
        val j = JSONObject().put("id", "p1").put("battery_pct", 80).put("charging", false).put("free_gb", 50.0)
            .put("storage_minutes_left", 200).put("recording", true).put("thermal", 0)
        for ((k, v) in kv) j.put(k, v ?: JSONObject.NULL)
        return PhoneReport.parse(j)
    }
    private fun alerts(p: PhoneReport, age: Double = 1.0, mode: String = "record") = HubAlerts.alertsFor(p, age, false, mode)
    private fun one(p: PhoneReport, kind: String, mode: String = "record") = alerts(p, mode = mode).filter { it.kind == kind }

    @Test fun aHealthyPhoneHasNoAlerts() { assertEquals(emptyList<HubAlert>(), alerts(r())) }

    @Test fun silentPhonesSayOnlyNotConnected() {
        val a = alerts(r("battery_pct" to 3), age = 20.0)
        assertEquals(listOf(HubAlert("contact", "warn", "not connected (last seen 20 s ago): open the app or fix its Wi-Fi")), a)
        assertEquals("bad", alerts(r(), age = 46.0)[0].level)
        assertEquals("warn", alerts(r(), age = 45.0)[0].level)
        assertEquals("not connected (last seen 3 min ago): open the app or fix its Wi-Fi", alerts(r(), age = 200.0)[0].text)
        assertEquals(emptyList<HubAlert>(), alerts(r(), age = 15.0))          // 15 s is still connected
    }

    @Test fun batteryWarnsOnMinutesLeft() {
        assertEquals(emptyList<HubAlert>(), one(r("minutes_left" to 30), "battery"))
        assertEquals(listOf(HubAlert("battery", "warn", "battery 80% · ~29 min left")), one(r("minutes_left" to 29.7), "battery"))
        assertEquals("warn", one(r("minutes_left" to 10), "battery")[0].level)
        assertEquals("bad", one(r("minutes_left" to 9), "battery")[0].level)
    }

    @Test fun batteryWithoutAnEstimateGoesByPercent() {
        assertEquals(emptyList<HubAlert>(), one(r("battery_pct" to 20), "battery"))
        assertEquals(listOf(HubAlert("battery", "warn", "battery 19%")), one(r("battery_pct" to 19), "battery"))
        assertEquals("warn", one(r("battery_pct" to 10), "battery")[0].level)
        assertEquals("bad", one(r("battery_pct" to 9), "battery")[0].level)
        assertEquals(emptyList<HubAlert>(), one(r("battery_pct" to 5, "charging" to true), "battery"))   // charging fine
    }

    @Test fun chargingButStillDraining() {
        assertEquals(listOf(HubAlert("battery", "warn", "charging but still draining (50%): use a stronger charger")),
            one(r("battery_pct" to 50, "charging" to true, "charge_rate" to -1.5), "battery"))
        assertEquals("bad", one(r("battery_pct" to 9, "charging" to true, "charge_rate" to -2), "battery")[0].level)
        assertEquals(emptyList<HubAlert>(), one(r("battery_pct" to 50, "charging" to true, "charge_rate" to -1.0), "battery"))
        assertEquals(emptyList<HubAlert>(), one(r("battery_pct" to 100, "charging" to true, "charge_rate" to -5), "battery"))
    }

    @Test fun heat() {
        assertEquals(listOf(HubAlert("heat", "bad", "too hot: recording stops to protect the phone")), one(r("thermal" to 4), "heat"))
        assertEquals(listOf(HubAlert("heat", "bad", "overheating: stream paused (still recording): move it off the charger")),
            one(r("thermal" to 3, "charging" to true), "heat"))
        assertEquals(listOf(HubAlert("heat", "warn", "hot")), one(r("thermal" to 2), "heat"))
        assertEquals(listOf(HubAlert("heat", "warn", "hot (41 C)")), one(r("temp_c" to 41.2), "heat"))
        assertEquals(listOf(HubAlert("heat", "warn", "hot (40 C)")), one(r("temp_c" to 40.0), "heat"))
        assertEquals(emptyList<HubAlert>(), one(r("temp_c" to 39.9, "thermal" to 1), "heat"))
    }

    @Test fun storage() {
        assertEquals(listOf(HubAlert("storage", "warn", "storage full in ~29 min (50 GB)")), one(r("storage_minutes_left" to 29), "storage"))
        assertEquals("warn", one(r("storage_minutes_left" to 10), "storage")[0].level)
        assertEquals("bad", one(r("storage_minutes_left" to 9), "storage")[0].level)
        assertEquals(emptyList<HubAlert>(), one(r("storage_minutes_left" to 30), "storage"))
        assertEquals(listOf(HubAlert("storage", "bad", "storage almost full (2 GB)")), one(r("free_gb" to 1.6, "storage_minutes_left" to null), "storage"))
        assertEquals(emptyList<HubAlert>(), one(r("free_gb" to 2.0, "storage_minutes_left" to null), "storage"))
    }

    @Test fun weakWifi() {
        assertEquals(listOf(HubAlert("wifi", "warn", "weak Wi-Fi (-76 dBm)")), one(r("wifi_rssi" to -76), "wifi"))
        assertEquals(emptyList<HubAlert>(), one(r("wifi_rssi" to -75), "wifi"))
    }

    @Test fun tipped() {
        assertEquals(listOf(HubAlert("tipped", "bad", "tipped over? (30 deg off)")), one(r("tilt_deg" to -30), "tipped"))
        assertEquals(emptyList<HubAlert>(), one(r("tilt_deg" to 25), "tipped"))
        assertEquals(listOf(HubAlert("tipped", "warn", "not being held? (phone put down or in a pocket, 40 deg off level)")),
            one(r("tilt_deg" to 40, "guest" to true), "tipped"))
    }

    @Test fun notRecordingOnlyMattersDuringTheShow() {
        assertEquals(listOf(HubAlert("recording", "warn", "not recording")), one(r("recording" to false), "recording"))
        assertEquals(listOf(HubAlert("recording", "bad", "not recording: storage full")), one(r("recording" to false, "error" to "storage full"), "recording"))
        assertEquals(emptyList<HubAlert>(), one(r("recording" to false), "recording", mode = "idle"))
        assertEquals(emptyList<HubAlert>(), one(r("recording" to null), "recording"))
    }

    @Test fun anErrorIsShownOnceAndNotNextToTheSameKind() {
        assertEquals(listOf(HubAlert("error", "warn", "camera busy")), one(r("error" to "camera busy"), "error"))
        // "battery low" beside a battery alert says nothing new
        assertEquals(emptyList<HubAlert>(), one(r("battery_pct" to 5, "error" to "battery too low"), "error"))
        assertEquals(emptyList<HubAlert>(), one(r("recording" to false, "error" to "camera busy"), "error"))   // already on the not-recording line
        assertEquals(emptyList<HubAlert>(), one(r("error" to ""), "error"))
    }

    @Test fun streamDownOnlyWhenAStreamIsWanted() {
        val p = r("streaming" to false)
        assertEquals(emptyList<HubAlert>(), alerts(p).filter { it.kind == "stream" })
        assertEquals("stream is down", HubAlerts.alertsFor(p, 1.0, true, "record").first { it.kind == "stream" }.text)
    }

    @Test fun reportsAreTypedAndJunkBecomesMissing() {
        val p = PhoneReport.parse(JSONObject("""{"id":"x","battery_pct":"lots","charging":"yes","thermal":3.7,"model":12,"free_gb":null,
            "files":[{"id":1,"name":"a.mp4","size":10},{"id":"bad"},5,{"id":2,"name":"../b.mp4","size":3}]}"""))
        assertNull(p.batteryPct); assertNull(p.charging); assertEquals(3, p.thermal); assertEquals("12", p.model); assertNull(p.freeGb)
        assertEquals(2, p.filesN)
        assertEquals(64, PhoneReport.parse(JSONObject().put("id", "a".repeat(100))).id.length)
    }

    @Test fun needsAPlugInReminderUnder30Percent() {
        assertEquals(emptyList<HubNeed>(), HubAlerts.needsFor(r(), 1.0, null, 3))
        assertEquals(listOf(HubNeed("charge", "warn", null, "battery 22%: plug it in before the next show")),
            HubAlerts.needsFor(r("battery_pct" to 22), 1.0, null, 0))
        assertEquals("bad", HubAlerts.needsFor(r("battery_pct" to 9), 1.0, null, 0)[0].level)
        assertEquals(emptyList<HubNeed>(), HubAlerts.needsFor(r("battery_pct" to 30), 1.0, null, 0))
        assertEquals(emptyList<HubNeed>(), HubAlerts.needsFor(r("battery_pct" to 5, "charging" to true), 1.0, null, 0))
    }

    @Test fun needsLowStorageWordedForWhereItCanGo() {
        val low = r("free_gb" to 1.0, "storage_minutes_left" to 40)
        assertEquals("low on storage (1 GB left). Copy its 4 files to PI RECORD now?", HubAlerts.needsFor(low, 1.0, "PI RECORD", 4)[0].text)
        assertEquals("collect", HubAlerts.needsFor(low, 1.0, "PI RECORD", 1)[0].action)
        assertEquals("low on storage (1 GB left), and no destination is ready to copy its 1 file to", HubAlerts.needsFor(low, 1.0, null, 1)[0].text)
        assertEquals("low on storage (1 GB left): free some space on the phone", HubAlerts.needsFor(low, 1.0, null, 0)[0].text)
        assertEquals(1, HubAlerts.needsFor(r("storage_minutes_left" to 29), 1.0, null, 0).size)
        assertEquals(emptyList<HubNeed>(), HubAlerts.needsFor(r("storage_minutes_left" to 30), 1.0, null, 0))
    }

    @Test fun nothingIsNeededFromAPhoneWeCannotHear() {
        assertTrue(HubAlerts.needsFor(r("battery_pct" to 5), 16.0, null, 0).isEmpty())
    }
}
