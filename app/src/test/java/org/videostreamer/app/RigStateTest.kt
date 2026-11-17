package org.videostreamer.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.videostreamer.app.stream.SendState

class RigStateTest {
    private val GB = 1_000_000_000L

    // --- status line / LIVE bar -------------------------------------------------------------

    @Test fun liveBarOnlyWhenConnected() {
        assertTrue(isLive(SendState.Connected))
        assertFalse(isLive(SendState.Connecting))
        assertFalse(isLive(SendState.Disconnected("x")))
        assertFalse(isLive(null))
    }

    @Test fun liveBarNeedsVideoActuallyFlowing() {
        // connected to the receiver but the camera produces nothing: must not claim LIVE
        assertFalse(isLive(SendState.Connected, videoFlowing = false))
        assertTrue(isLive(SendState.Connected, videoFlowing = true))
        assertEquals("REC 00:05 · no video", statusLine(true, 5, SendState.Connected, null, videoFlowing = false))
    }

    @Test fun statusShowsRecordingAndLive() {
        assertEquals("REC 00:42 · LIVE", statusLine(true, 42, SendState.Connected, null))
    }

    @Test fun disconnectKeepsRecordingStateAndGreysLive() {
        assertEquals("REC 01:05 · stream reconnecting", statusLine(true, 65, SendState.Disconnected("lost"), null))
        assertFalse(isLive(SendState.Disconnected("lost")))
    }

    @Test fun unreachableDestinationStillRecordsAndSaysNoStream() {
        // connecting forever to a missing receiver: the recording line stays and mentions the stream.
        assertEquals("REC 00:10 · stream connecting", statusLine(true, 10, SendState.Connecting, null))
    }

    @Test fun recordingWithoutStreamHasNoStreamText() {
        assertEquals("REC 00:03", statusLine(true, 3, null, null))
    }

    @Test fun refusalNoticeShownWhenNotRecording() {
        assertEquals("Not recording: storage full", statusLine(false, 0, null, "storage full"))
    }

    @Test fun idleSaysReady() {
        assertEquals("Ready", statusLine(false, 0, null, null))
    }

    @Test fun hoursRolloverInClock() {
        assertEquals("REC 1:02:03", statusLine(true, 3723, null, null))
    }

    // --- storage ----------------------------------------------------------------------------

    @Test fun lowStorageRefusesToStart() {
        assertNotNull(RigPolicy.refuseStart(freeBytes = 1 * GB))
        assertNull(RigPolicy.refuseStart(freeBytes = 5 * GB))
    }

    @Test fun storageUnder500MbStopsRecordingCleanly() {
        val a = RigPolicy.actions(Conditions(freeBytes = 400_000_000L, batteryPct = 80, thermal = 0), recording = true, streaming = true)
        assertTrue(a.contains(Action.StopRecording))
        val ok = RigPolicy.actions(Conditions(freeBytes = 2 * GB, batteryPct = 80, thermal = 0), recording = true, streaming = true)
        assertTrue(ok.isEmpty())
    }

    // --- heat and battery -------------------------------------------------------------------

    @Test fun severeHeatStopsStreamFirstButKeepsRecording() {
        val a = RigPolicy.actions(Conditions(5 * GB, 80, thermal = 3), recording = true, streaming = true)
        assertEquals(listOf(Action.StopStream), a)
    }

    @Test fun criticalHeatStopsRecordingToo() {
        val a = RigPolicy.actions(Conditions(5 * GB, 80, thermal = 4), recording = true, streaming = true)
        assertTrue(a.contains(Action.StopStream)); assertTrue(a.contains(Action.StopRecording))
    }

    @Test fun lowBatteryKeepsRecordingAndStreaming() {
        val a = RigPolicy.actions(Conditions(5 * GB, batteryPct = 5, thermal = 0), recording = true, streaming = true)
        assertTrue(a.isEmpty())
    }

    @Test fun unpluggedAndNearlyDeadStopsRecordingCleanlyBeforeThePhoneDies() {
        val a = RigPolicy.actions(Conditions(5 * GB, batteryPct = 2, thermal = 0, charging = false), recording = true, streaming = true)
        assertTrue(a.contains(Action.StopRecording)); assertTrue(a.contains(Action.StopStream))
    }

    @Test fun pluggedInAtLowBatteryKeepsEverythingRunning() {
        val a = RigPolicy.actions(Conditions(5 * GB, batteryPct = 4, thermal = 0, charging = true), recording = true, streaming = true)
        assertTrue(a.isEmpty())
    }

    @Test fun startsRecordingAtAnyBatteryAboveTheFinalizeLevel() {
        assertNull(RigPolicy.refuseStart(freeBytes = 50 * GB, batteryPct = 5, charging = false))
        assertNull(RigPolicy.refuseStart(freeBytes = 50 * GB, batteryPct = 15, charging = true))
        assertEquals("battery empty", RigPolicy.refuseStart(freeBytes = 50 * GB, batteryPct = 2, charging = false))
    }

    @Test fun nothingToStopWhenNotRunning() {
        val a = RigPolicy.actions(Conditions(100L, 1, 4), recording = false, streaming = false)
        assertTrue(a.isEmpty())
    }

    // --- permissions / camera in use --------------------------------------------------------

    @Test fun permissionDeniedReportsWhatIsMissing() {
        assertEquals("camera permission needed", RigPolicy.missingPermissionNotice(camera = false, notifications = true))
        assertEquals("notification permission needed", RigPolicy.missingPermissionNotice(camera = true, notifications = false))
        assertNull(RigPolicy.missingPermissionNotice(camera = true, notifications = true))
    }

    @Test fun cameraInUseReportsErrorWithoutCrashLoop() {
        val r = CameraRetry(maxAttempts = 3)
        assertTrue(r.shouldRetry()); assertTrue(r.shouldRetry()); assertTrue(r.shouldRetry())
        assertFalse(r.shouldRetry())
        assertEquals("camera busy or unavailable", RigPolicy.CAMERA_ERROR)
    }

    @Test fun doesNotRestartATooHotPhoneThePiKeepsAskingFor() {
        assertEquals("too hot", RigPolicy.refuseStart(10_000_000_000L, 80, true, thermal = RigPolicy.THERMAL_CRITICAL))
        assertNull(RigPolicy.refuseStart(10_000_000_000L, 80, true, thermal = RigPolicy.THERMAL_SEVERE))
    }

    // --- lost host.local: a Pi restart rides through, walking off the Wi-Fi ends the file after 2 min ----------
    @Test fun lostContactOnlyAfterTwoMinutes() {
        val t0 = 1_000_000L
        assertFalse(RigPolicy.lostContact(t0, t0 + 119_000))
        assertTrue(RigPolicy.lostContact(t0, t0 + 121_000))
    }

    @Test fun neverConnectedIsNotLost() {
        assertFalse(RigPolicy.lostContact(0L, 10_000_000L))
    }
}
