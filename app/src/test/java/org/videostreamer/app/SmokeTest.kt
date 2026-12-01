package org.videostreamer.app

import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

class SmokeTest {
    @Test fun toolchainRunsUnitTests() { assertEquals(4, 2 + 2) }

    /** The version the phone reports (and the control rooms show) is the one installed. 0.26 shipped saying 0.25. */
    @Test fun theReportedVersionIsTheBuiltVersion() {
        val gradle = listOf(File("build.gradle.kts"), File("app/build.gradle.kts")).filter { it.exists() }.map { it.readText() }.first { it.contains("versionName") }
        val name = Regex("""versionName\s*=\s*"([^"]+)"""").find(gradle)!!.groupValues[1]
        val code = Regex("""versionCode\s*=\s*(\d+)""").find(gradle)!!.groupValues[1]
        assertEquals(name, BuildConfigVersion.NAME)
        assertEquals("0.31", name)
        assertEquals(name.substringAfter('.').toInt().toString(), code)      // 0.31 is versionCode 31
    }
}
