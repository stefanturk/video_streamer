package org.videostreamer.app

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class UplinkProtocolTest {
    private fun report(
        id: String = "pixel-8a-3f9c", battery: Int = 82, minutesLeft: Int? = 214, tilt: Int? = 2, error: String? = null,
    ) = StatusReport(id, "Pixel 8a", "0.14", battery, false, minutesLeft, 36.5, 0, 41.2, 105, -58, 433, true, 642, true, true, 1.0f, tilt, "landscape", error)

    @Test fun reportSaysHowLongThePhoneHoldsEachFrame() {
        val j = JSONObject(report().copy(encMs = 180, sendMs = 210, encMode = "low-latency").toJson())
        assertEquals(180, j.getInt("enc_ms")); assertEquals(210, j.getInt("send_ms")); assertEquals("low-latency", j.getString("enc_mode"))
        val u = JSONObject(report().toJson())
        assertTrue(u.isNull("enc_ms")); assertTrue(u.isNull("send_ms")); assertTrue(u.isNull("enc_mode"))     // unknown, never a made-up 0
    }

    @Test fun reportSaysTheCamerasZoomRangeSoTheIpadShowsOnlyRealSteps() {
        val j = JSONObject(report().copy(zoom = 2f, zoomMin = 0.5f, zoomMax = 8f).toJson())
        assertEquals(2.0, j.getDouble("zoom"), 0.001)
        assertEquals(0.5, j.getDouble("zoom_min"), 0.001)
        assertEquals(8.0, j.getDouble("zoom_max"), 0.001)
        assertTrue(JSONObject(report().toJson()).isNull("zoom_min"))     // camera not bound yet: unknown, not made up
    }

    @Test fun reportSaysWhetherFeatureMeIsPressed() {
        assertFalse(JSONObject(report().toJson()).getBoolean("feature"))
        assertTrue(JSONObject(report().copy(feature = true).toJson()).getBoolean("feature"))
    }

    @Test fun replySaysWhetherThePiFeaturesUs() {
        assertEquals(true, parseReply("""{"stream":true,"snapshot_every":5,"commands":[],"featured":true}""")!!.featured)
        assertNull(parseReply("""{"stream":true,"snapshot_every":5,"commands":[]}""")!!.featured)   // old server
    }

    @Test fun featureButtonFollowsThePiExceptRightAfterAPress() {
        // pressed 1 s ago, the Pi has not heard yet: keep showing the press
        assertTrue(featureAfterReply(want = true, featured = false, nowMs = 10_000, pressedAtMs = 9_000))
        // the iPad tapped another camera (or the show is off): the button goes off
        assertFalse(featureAfterReply(want = true, featured = false, nowMs = 20_000, pressedAtMs = 9_000))
        assertTrue(featureAfterReply(want = true, featured = true, nowMs = 20_000, pressedAtMs = 9_000))
        // an old server says nothing: the button is ours
        assertTrue(featureAfterReply(want = true, featured = null, nowMs = 20_000, pressedAtMs = 9_000))
        // let go 1 s ago and the Pi still says featured: stay off
        assertFalse(featureAfterReply(want = false, featured = true, nowMs = 10_000, pressedAtMs = 9_000))
    }

    @Test fun featureMeIsOnlyOfferedWhenConnectedAndAShowIsOn() {
        assertTrue(featureAvailable(connected = true, showOn = true, featured = false))
        assertFalse(featureAvailable(connected = false, showOn = true, featured = false))    // off the the rig's router Wi-Fi
        assertFalse(featureAvailable(connected = true, showOn = false, featured = false))    // no show yet
        assertTrue(featureAvailable(connected = true, showOn = null, featured = false))      // an old server says nothing: leave it
        assertTrue(featureAvailable(connected = false, showOn = false, featured = true))     // already featured: it can always be switched off
    }

    @Test fun featureMeWorksWhileStreamingOnlyEvenThoughNothingIsRecording() {
        assertTrue(featureAvailable(connected = true, showOn = false, featured = false, live = true))     // Streaming mode: no show, but live
        assertFalse(featureAvailable(connected = true, showOn = false, featured = false, live = false))   // Logo mode
        assertFalse(featureAvailable(connected = false, showOn = false, featured = false, live = true))   // still needs the the rig's router Wi-Fi
    }

    @Test fun theReplyCarriesWhetherTheRigIsLive() {
        val r = parseReply("""{"ok":true,"stream":true,"record":false,"live":true,"snapshot_every":30,"commands":[]}""")
        assertEquals(true, r?.live); assertEquals(false, r?.record)
        assertEquals(null, parseReply("""{"ok":true,"stream":false,"snapshot_every":30,"commands":[]}""")?.live)
    }

    @Test fun theReplyCarriesWhetherAShowIsOn() {
        assertEquals(true, parseReply("""{"stream":true,"record":true,"commands":[]}""")!!.record)
        assertEquals(false, parseReply("""{"stream":false,"record":false,"commands":[]}""")!!.record)
    }

    @Test fun cropCommandIsParsed() {
        val c = parseReply("""{"stream":true,"snapshot_every":5,"commands":[{"cmd":"crop","x":0.25,"y":0.75,"scale":2.0,"ramp_s":4.0}]}""")!!.commands[0]
        assertEquals("crop", c.cmd)
        assertEquals(0.25, c.x!!, 1e-9); assertEquals(0.75, c.y!!, 1e-9); assertEquals(2.0, c.scale!!, 1e-9); assertEquals(4.0, c.rampS!!, 1e-9)
    }

    @Test fun reportJsonHasEveryFieldTheServerExpects() {
        val j = JSONObject(report().toJson())
        for (k in listOf("id", "model", "app", "battery_pct", "charging", "minutes_left", "temp_c", "thermal", "free_gb", "storage_minutes_left",
            "wifi_rssi", "wifi_mbps", "recording", "rec_seconds", "streaming", "stream_ok", "zoom", "tilt_deg", "orientation"))
            assertTrue("missing $k", j.has(k))
        assertEquals("pixel-8a-3f9c", j.getString("id"))
        assertEquals(82, j.getInt("battery_pct"))
        assertEquals(41.2, j.getDouble("free_gb"), 0.01)
        assertTrue(j.getBoolean("recording"))
    }

    @Test fun unknownValuesAreJsonNullNotZero() {
        val j = JSONObject(report(minutesLeft = null, tilt = null).toJson())
        assertTrue(j.isNull("minutes_left")); assertTrue(j.isNull("tilt_deg")); assertTrue(j.isNull("error"))
    }

    @Test fun errorTextIsEscaped() {
        val j = JSONObject(report(error = "camera \"busy\"\nretrying").toJson())
        assertEquals("camera \"busy\"\nretrying", j.getString("error"))
    }

    @Test fun replyIsParsed() {
        val r = parseReply("""{"ok":true,"stream_to":"192.168.8.161:9001","stream":true,"snapshot_every":60,
            "commands":[{"cmd":"zoom","value":2.0},{"cmd":"snapshot"},{"cmd":"set_snapshot_every","seconds":15}]}""")!!
        assertEquals("192.168.8.161:9001", r.streamTo); assertTrue(r.stream); assertEquals(60, r.snapshotEvery)
        assertEquals(listOf("zoom", "snapshot", "set_snapshot_every"), r.commands.map { it.cmd })
        assertEquals(2.0, r.commands[0].value!!, 0.0); assertEquals(15, r.commands[2].seconds)
    }

    @Test fun garbageReplyIsNullNotACrash() {
        assertNull(parseReply("")); assertNull(parseReply("<html>")); assertNull(parseReply("[1]"))
    }

    @Test fun replyWithoutOptionalFieldsUsesSafeDefaults() {
        val r = parseReply("""{"ok":true}""")!!
        assertNull(r.streamTo); assertFalse(r.stream); assertEquals(0, r.commands.size)
    }

    // --- what to do about the stream ---------------------------------------------------------
    @Test fun startsStreamWhenWantedAndNotSending() =
        assertEquals(StreamAction.Start("h:9000"), streamAction(true, "h:9000", sending = false, lastDest = null, cameraOn = true))

    @Test fun restartsWhenTheServerMovesTheDestination() =
        assertEquals(StreamAction.Start("h:9005"), streamAction(true, "h:9005", sending = true, lastDest = "h:9000", cameraOn = true))

    @Test fun leavesAnAlreadyRunningStreamAlone() =
        assertEquals(StreamAction.None, streamAction(true, "h:9000", sending = true, lastDest = "h:9000", cameraOn = true))

    @Test fun stopsWhenNotWanted() =
        assertEquals(StreamAction.Stop, streamAction(false, "h:9000", sending = true, lastDest = "h:9000", cameraOn = true))

    @Test fun aStreamStartedByHandIsReplacedByTheServersDestination() =
        assertEquals(StreamAction.Start("pi:9100"), streamAction(true, "pi:9100", sending = true, lastDest = null, cameraOn = true))

    @Test fun doesNothingWhenNotWantedAndNotSending() =
        assertEquals(StreamAction.None, streamAction(false, "h:9000", sending = false, lastDest = null, cameraOn = true))

    @Test fun noStreamWithoutCameraOrDestination() {
        assertEquals(StreamAction.None, streamAction(true, "h:9000", false, null, cameraOn = false))
        assertEquals(StreamAction.None, streamAction(true, null, false, null, cameraOn = true))
    }

    // --- battery time left -------------------------------------------------------------------
    @Test fun noEstimateUntilThereIsEnoughHistory() {
        val t = BatteryTrend(); t.add(0, 90, false); t.add(60_000, 90, false)
        assertNull(t.minutesLeft(90))
    }

    @Test fun estimateFromDrainRate() {
        val t = BatteryTrend()
        t.add(0, 90, false); t.add(10 * 60_000, 88, false); t.add(20 * 60_000, 86, false)   // 2 % per 10 min
        assertEquals(430, t.minutesLeft(86))       // 86 / 0.2 per minute
    }

    @Test fun chargingMeansNoEstimateAndResetsHistory() {
        val t = BatteryTrend(); t.add(0, 50, false); t.add(600_000, 48, false)
        t.add(700_000, 49, true)
        assertNull(t.minutesLeft(49))
        t.add(800_000, 49, false); t.add(900_000, 49, false)
        assertNull(t.minutesLeft(49))               // history restarted
    }

    @Test fun oldSamplesFallOutOfTheWindow() {
        val t = BatteryTrend()
        t.add(0, 100, false); t.add(60 * 60_000, 60, false)           // fast drain an hour ago...
        t.add(70 * 60_000, 59, false); t.add(100 * 60_000, 57, false)  // ...slow now (window is the last 30 min)
        assertEquals(57 / (2.0 / 30)  , t.minutesLeft(57)!!.toDouble(), 3.0)
    }

    @Test fun noDropMeansNoEstimate() {
        val t = BatteryTrend(); t.add(0, 70, false); t.add(10 * 60_000, 70, false)
        assertNull(t.minutesLeft(70))
    }

    // --- charging: how fast it is really filling (or still draining) ------------------------------
    @Test fun chargeRateIsPercentPerHourWhileOnTheCharger() {
        val t = BatteryTrend(); t.add(0, 50, true); t.add(10 * 60_000, 55, true)
        assertEquals(30.0, t.chargeRatePerHour()!!, 0.1)                 // +5 % in 10 min
    }

    @Test fun chargingButStillDrainingIsANegativeRate() {
        val t = BatteryTrend(); t.add(0, 50, true); t.add(10 * 60_000, 48, true)
        assertEquals(-12.0, t.chargeRatePerHour()!!, 0.1)
    }

    @Test fun chargeRateNeedsFiveMinutesAndForgetsWhenUnplugged() {
        val t = BatteryTrend(); t.add(0, 50, true); t.add(60_000, 51, true)
        assertNull(t.chargeRatePerHour())
        t.add(10 * 60_000, 55, true); assertNotNull(t.chargeRatePerHour())
        t.add(11 * 60_000, 55, false); assertNull(t.chargeRatePerHour())
    }

    @Test fun reportCarriesTheChargeRate() {
        assertEquals(24.0, JSONObject(report().copy(chargeRate = 24.0).toJson()).getDouble("charge_rate"), 0.001)
        assertTrue(JSONObject(report().toJson()).isNull("charge_rate"))
    }

    // --- storage / tilt ----------------------------------------------------------------------
    @Test fun storageMinutesAtTheRecordingBitrate() {
        assertEquals(1025, storageMinutesLeft(400_000_000_000L))
        assertEquals(0, storageMinutesLeft(0))
    }

    @Test fun tiltIsTheAngleBetweenTheGravityAtStartAndNow() {
        assertEquals(0f, tiltDegrees(floatArrayOf(0f, 9.8f, 0f), floatArrayOf(0f, 9.8f, 0f))!!, 0.1f)
        assertEquals(90f, tiltDegrees(floatArrayOf(0f, 9.8f, 0f), floatArrayOf(9.8f, 0f, 0f))!!, 0.1f)
        assertEquals(45f, tiltDegrees(floatArrayOf(0f, 9.8f, 0f), floatArrayOf(6.93f, 6.93f, 0f))!!, 0.2f)
    }

    @Test fun tiltIsUnknownForABrokenSensor() {
        assertNull(tiltDegrees(floatArrayOf(0f, 0f, 0f), floatArrayOf(0f, 9.8f, 0f)))
        assertNull(tiltDegrees(null, floatArrayOf(0f, 9.8f, 0f)))
    }

    @Test fun phoneIdIsAUrlSafeSlug() {
        assertEquals("pixel-8a-3f9c", phoneId("Pixel 8a", "3F9C1234"))
        assertEquals("a-b-0000", phoneId("A/B ", ""))
    }

    // --- v2: long-poll, latency, stream size ------------------------------------------------
    @Test fun replyCarriesStreamSizeAndSrtLatency() {
        val r = parseReply("""{"ok":true,"stream":true,"size":"720p","srt_latency_ms":150}""")!!
        assertEquals("720p", r.size); assertEquals(150, r.srtLatencyMs)
    }

    @Test fun replyWithoutSizeOrLatencyKeepsThePhonesOwnAndALanLatency() {
        val r = parseReply("""{"ok":true}""")!!
        assertNull(r.size); assertEquals(200, r.srtLatencyMs)
    }

    @Test fun sillyLatencyIsClampedToSomethingSafe() {
        assertEquals(60, parseReply("""{"srt_latency_ms":1}""")!!.srtLatencyMs)
        assertEquals(2000, parseReply("""{"srt_latency_ms":99999}""")!!.srtLatencyMs)
    }

    @Test fun statusReportsTheActualStreamSize() {
        val j = JSONObject(report().copy(streamSize = "1920x1080").toJson())
        assertEquals("1920x1080", j.getString("stream_size"))
        assertTrue(JSONObject(report().toJson()).isNull("stream_size"))
    }

    @Test fun bitrateScalesWithTheStreamSize() {
        assertEquals(6_000_000, streamBitrate(1920, 1080))
        assertEquals(3_000_000, streamBitrate(1280, 720))
    }

    @Test fun previewTargetFollowsTheWantedSizeAndDefaultsTo1080p() {
        assertEquals(1280 to 720, previewTarget("720p"))
        assertEquals(1920 to 1080, previewTarget("1080p"))
        assertEquals(1920 to 1080, previewTarget(null))
        assertEquals(1920 to 1080, previewTarget("8k"))
    }

    @Test fun reconnectsFastFirstThenBacksOff() {
        assertEquals(300L, retryDelayMs(0, 5000)); assertEquals(600L, retryDelayMs(1, 5000))
        assertEquals(5000L, retryDelayMs(5, 5000)); assertEquals(5000L, retryDelayMs(40, 5000))
        assertEquals(30L, retryDelayMs(0, 30))
    }

    @Test fun pollPathAsksTheServerToHoldTheAnswer() = assertEquals("/api/phone/poll?wait=4", pollPath(4))

    // --- the Pi says record / don't record ---------------------------------------------------------
    @Test fun recordStateIsParsedAndMissingMeansNoOpinion() {
        assertEquals(true, parseReply("""{"record":true}""")!!.record)
        assertEquals(false, parseReply("""{"record":false}""")!!.record)
        assertNull(parseReply("""{"ok":true}""")!!.record)
    }

    @Test fun reportSaysThePhoneFollowsTheRecordState() =
        assertTrue(JSONObject(report().toJson()).getBoolean("follows_record"))

    @Test fun startsWhenThePiWantsRecordingAndRetriesAtMostEvery5s() {
        assertEquals(RecordAction.Start, recordAction(true, recording = false, cameraOn = true, nowMs = 10_000, lastStartMs = 0))
        assertEquals(RecordAction.None, recordAction(true, recording = false, cameraOn = true, nowMs = 10_000, lastStartMs = 7_000))
        assertEquals(RecordAction.None, recordAction(true, recording = true, cameraOn = true, nowMs = 10_000, lastStartMs = 0))
        assertEquals(RecordAction.Start, recordAction(true, recording = false, cameraOn = false, nowMs = 10_000, lastStartMs = 0))  // queued until bound
    }

    @Test fun stopsOnlyWhenThePiSaysSoNeverBecauseThePiIsGone() {
        assertEquals(RecordAction.Stop, recordAction(false, recording = true, cameraOn = true, nowMs = 0, lastStartMs = 0))
        assertEquals(RecordAction.None, recordAction(null, recording = true, cameraOn = true, nowMs = 0, lastStartMs = 0))
        // no reply for ten minutes (left the Wi-Fi): still recording; when contact returns with record=true nothing restarts
        assertEquals(RecordAction.None, recordAction(null, recording = true, cameraOn = true, nowMs = 600_000, lastStartMs = 0))
        assertEquals(RecordAction.None, recordAction(true, recording = true, cameraOn = true, nowMs = 700_000, lastStartMs = 0))
        assertEquals(RecordAction.None, recordAction(false, recording = false, cameraOn = true, nowMs = 0, lastStartMs = 0))
    }

    @Test fun phoneScreenSaysWhatItIsDoingAndWhyNot() {
        // connected: nothing about the Video Streamer server at all, just what the phone is doing
        assertEquals("● RECORDING  3:05", phoneStatus(true, 185, connected = true, everConnected = true, notice = null))
        assertEquals("Off air\nWaiting for the show", phoneStatus(false, 0, true, true, null))
        assertEquals("Off air\nWaiting for the show", phoneStatus(false, 0, true, true, null, live = false))
        assertEquals("● STREAMING\nnot recording", phoneStatus(false, 0, true, true, null, live = true))
        assertEquals("Not recording: storage full", phoneStatus(false, 0, true, true, "storage full"))
        // not connected: the second line is gone; the red warning card (controlRoomWarning) says it
        assertEquals("Off air", phoneStatus(false, 0, false, false, null))
        assertEquals("● RECORDING  0:09", phoneStatus(true, 9, false, true, null))
        assertEquals("● RECORDING  0:09\nstorage low", phoneStatus(true, 9, true, true, "storage low"))
    }

    @Test fun noControlRoomIsAnUrgentWarningOnlyWhenThereIsNoContact() {
        assertNull(controlRoomWarning(connected = true, everConnected = true, recording = true))
        assertEquals("NO CONTROL ROOM\nCan't reach the Pi. Check this phone's Wi-Fi", controlRoomWarning(false, false, false))
        assertEquals("LOST THE CONTROL ROOM\nStill recording. Check this phone's Wi-Fi", controlRoomWarning(false, true, true))
        assertEquals("LOST THE CONTROL ROOM\nCheck this phone's Wi-Fi", controlRoomWarning(false, true, false))
    }

    private val gw1 = 0x0108A8C0          // 192.168.8.1 (little-endian int like WifiManager's dhcpInfo)
    private val gw2 = 0x4400A8C0          // 192.168.0.68

    @Test fun wifiReasonSaysWhyThePiCannotBeReached() {
        // not on Wi-Fi at all
        assertEquals("This phone is not on Wi-Fi. Join \"the rig's router\"", wifiReason(WifiNow(false, 0, null), WifiGood(gw1, "the rig's router")))
        assertEquals("This phone is not on Wi-Fi. Join the show's Wi-Fi", wifiReason(WifiNow(false, 0, null), null))
        // on a different network than where the Pi last answered (the router's address differs)
        assertEquals("Wrong Wi-Fi: this phone is on \"Home\". Join \"the rig's router\"", wifiReason(WifiNow(true, gw2, "Home"), WifiGood(gw1, "the rig's router")))
        assertEquals("Wrong Wi-Fi. Join \"the rig's router\"", wifiReason(WifiNow(true, gw2, null), WifiGood(gw1, "the rig's router")))
        assertEquals("Wrong Wi-Fi. Join the Wi-Fi the Pi is on", wifiReason(WifiNow(true, gw2, null), WifiGood(gw1, null)))
        // same network as before, still no answer: the Pi or the router
        assertEquals("On Wi-Fi \"the rig's router\", but the Pi is not answering. Check the Pi and the router are on", wifiReason(WifiNow(true, gw1, "the rig's router"), WifiGood(gw1, "the rig's router")))
        assertEquals("On Wi-Fi, but the Pi is not answering. Check the Pi and the router are on", wifiReason(WifiNow(true, gw1, null), WifiGood(gw1, null)))
        // never been connected: nothing to compare with, no guessing about the network
        assertEquals("On Wi-Fi \"Home\", but the Pi is not answering. Check the Pi and the router are on", wifiReason(WifiNow(true, gw2, "Home"), null))
        // facts unknown: no reason
        assertNull(wifiReason(null, WifiGood(gw1, "the rig's router")))
    }

    @Test fun theOsPlaceholderForAHiddenNetworkNameIsNotShown() {
        assertNull(cleanSsid("<unknown ssid>"))
        assertNull(cleanSsid("\"\""))
        assertNull(cleanSsid(null))
        assertEquals("the rig's router", cleanSsid("\"the rig's router\""))
        assertEquals("the rig's router", cleanSsid("the rig's router"))
    }

    @Test fun theRedCardCarriesTheWifiReasonOnItsSecondLine() {
        val why = WifiNow(false, 0, null)
        assertEquals("NO CONTROL ROOM\nThis phone is not on Wi-Fi. Join the show's Wi-Fi", controlRoomWarning(false, false, false, why, null))
        assertEquals("LOST THE CONTROL ROOM\nStill recording. This phone is not on Wi-Fi. Join \"the rig's router\"", controlRoomWarning(false, true, true, why, WifiGood(gw1, "the rig's router")))
        assertNull(controlRoomWarning(true, true, true, why, null))                 // connected: nothing to say
        assertEquals("LOST THE CONTROL ROOM\nCheck this phone's Wi-Fi", controlRoomWarning(false, true, false))   // facts unknown: as before
    }

    @Test fun lowBatteryOffTheChargerAsksToBePluggedIn() {
        assertNull(batteryNudge(50, false)); assertNull(batteryNudge(15, true)); assertNull(batteryNudge(21, false))
        assertEquals("PLUG ME IN\nBattery 20%", batteryNudge(20, false))
        assertEquals("PLUG ME IN NOW\nBattery 9%", batteryNudge(9, false))
        assertNull(batteryNudge(9, true))                                   // on the charger: nothing to say
    }

    @Test fun lowStorageAsksForTheFilesToBeCopiedOff() {
        assertNull(storageNudge(40.0, 120)); assertNull(storageNudge(2.0, 30))        // plenty: nothing to say
        assertEquals("LOW ON STORAGE\n12 min of recording left. Copy files off", storageNudge(5.0, 12))
        assertEquals("STORAGE ALMOST FULL\n4 min of recording left. Copy files off", storageNudge(1.0, 4))
        assertEquals("STORAGE ALMOST FULL\n0 min of recording left. Copy files off", storageNudge(0.1, 0))
        assertEquals("LOW ON STORAGE\n1.5 GB left. Copy files off", storageNudge(1.5, 45))   // few GB but still some minutes by the estimate
    }

    @Test fun replyCarriesWhetherThePhoneIsOnTheTvs() {
        assertEquals(true, parseReply("""{"ok":true,"stream":true,"snapshot_every":60,"commands":[],"on_air":true}""")!!.onAir)
        assertEquals(false, parseReply("""{"ok":true,"stream":false,"snapshot_every":60,"commands":[],"on_air":false}""")!!.onAir)
        assertNull(parseReply("""{"ok":true,"stream":false,"snapshot_every":60,"commands":[]}""")!!.onAir)   // old server
    }

    @Test fun `record_only says to leave the live stream path out, and an old server says nothing`() {
        assertEquals(true, parseReply("""{"stream":false,"snapshot_every":5,"commands":[],"record_only":true}""")!!.recordOnly)
        assertEquals(false, parseReply("""{"stream":false,"snapshot_every":5,"commands":[],"record_only":false}""")!!.recordOnly)
        assertNull(parseReply("""{"stream":true,"snapshot_every":5,"commands":[]}""")!!.recordOnly)
    }

    @Test fun trackInitIsReadFromTheReplyAndAbsentMeansNoTracker() {
        val none = parseReply("""{"ok":true,"stream":false,"snapshot_every":60,"commands":[]}""")!!
        assertNull(none.trackInit)                                                          // an older server, or the Follow switch is off
        val r = parseReply("""{"ok":true,"stream":false,"snapshot_every":60,"commands":[],"track_init":[{"id":"p1","x":0.4,"y":0.6},{"id":"p2","x":0.7,"y":0.5}]}""")!!
        assertEquals(listOf("p1" to 0.4f, "p2" to 0.7f), r.trackInit!!.map { it.id to it.x })
    }

    @Test fun badTrackInitEntriesAreSkippedNotTrusted() {
        val r = parseReply("""{"ok":true,"commands":[],"track_init":[{"id":"","x":0.4,"y":0.6},{"id":"a","x":1.5,"y":0.6},{"id":"b","x":0.4},{"id":"c","x":0.2,"y":0.3},"x",null]}""")!!
        assertEquals(listOf("c"), r.trackInit!!.map { it.id })
    }

    @Test fun trackPositionsGoOutAsTheBodyTheServerReads() {
        val j = org.json.JSONObject(String(trackBody("pixel-1", listOf(org.videostreamer.app.tracker.TrackFix("p1", 0.41f, 0.9f)))))
        assertEquals("pixel-1", j.getString("id"))
        assertEquals("p1", j.getJSONArray("track").getJSONObject(0).getString("id"))
        assertEquals(0.41, j.getJSONArray("track").getJSONObject(0).getDouble("x"), 0.001)
        assertEquals(0.9, j.getJSONArray("track").getJSONObject(0).getDouble("conf"), 0.001)
    }

    @Test fun theStatusSaysThePhoneHasATracker() {
        assertTrue(org.json.JSONObject(report().toJson()).getBoolean("tracker"))
    }
}
