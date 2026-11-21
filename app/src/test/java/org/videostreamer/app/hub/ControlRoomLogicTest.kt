package org.videostreamer.app.hub

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ControlRoomLogicTest {
    @Test fun theRoleIsCameraUnlessChosen() {
        assertEquals(Role.CAMERA, Role.parse(null)); assertEquals(Role.CAMERA, Role.parse("junk"))
        assertEquals(Role.BOTH, Role.parse("BOTH")); assertEquals(Role.CONTROL_ROOM, Role.parse(Role.CONTROL_ROOM.name))
        assertTrue(Role.CAMERA.films); assertFalse(Role.CAMERA.hosts)
        assertFalse(Role.CONTROL_ROOM.films); assertTrue(Role.CONTROL_ROOM.hosts)
        assertTrue(Role.BOTH.films); assertTrue(Role.BOTH.hosts)
    }

    @Test fun stopNeedsASecondTapWithinFourSeconds() {
        val s = StopConfirm()
        assertFalse(s.press(0)); assertTrue(s.armed(1_000))
        assertTrue(s.press(3_000)); assertFalse(s.armed(3_001))               // stopped, and disarmed
        assertFalse(s.press(10_000)); assertFalse(s.press(14_001))           // too slow: that tap only arms it again
        assertTrue(s.press(15_000))
    }

    @Test fun anotherControlRoomIsAnyOtherVideostreamerServiceName() {
        assertEquals(listOf("pixel-7-ab12"), otherControlRooms(setOf("videostreamer-pixel-8a-1234", "videostreamer-pixel-7-ab12", "printer"), "videostreamer-pixel-8a-1234"))
        assertEquals(emptyList<String>(), otherControlRooms(setOf("videostreamer-pixel-8a-1234"), "videostreamer-pixel-8a-1234"))
        assertEquals(listOf("pixel-8a-1234"), otherControlRooms(setOf("videostreamer-pixel-8a-1234"), null))   // not registered yet: anything is another
    }

    @Test fun tilesAreLaidOutInAGridThatFitsTheCount() {
        assertEquals(1, gridColumns(1)); assertEquals(2, gridColumns(2)); assertEquals(2, gridColumns(4))
        assertEquals(3, gridColumns(5)); assertEquals(3, gridColumns(9)); assertEquals(4, gridColumns(16))
    }

    @Test fun theHeaderCountsConnectedPhones() {
        assertEquals("No phones yet", connectedLine(0, 0)); assertEquals("3 of 4 phones connected", connectedLine(3, 4))
        assertEquals("1 phone connected", connectedLine(1, 1))
    }

    @Test fun recordingTimeReadsLikeAClock() {
        assertEquals("0:05", clock(5)); assertEquals("12:34", clock(754)); assertEquals("1:02:03", clock(3723))
    }
}
