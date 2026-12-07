package org.videostreamer.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ServerBookTest {
    private class FakeStore : KeyValueStore {
        val m = HashMap<String, String>()
        override fun get(k: String): String? = m[k]
        override fun put(k: String, v: String) { m[k] = v }
    }

    @Test fun repliesCarryTheAddressesTheyAreSentWith() {
        val r = parseReply("""{"ok":true,"stream_to":"192.168.8.161:9100","stream":false,"snapshot_every":30,"commands":[],"addresses":["http://192.168.8.161","http://192.168.68.53","","http://pi.lan"]}""")!!
        assertEquals(listOf("http://192.168.8.161", "http://192.168.68.53", "http://pi.lan"), r.addresses)
    }

    @Test fun anOldServerWithoutAddressesIsStillUnderstood() {
        val r = parseReply("""{"ok":true,"stream":false,"snapshot_every":30,"commands":[]}""")!!
        assertNull(r.addresses)
    }

    @Test fun candidatesAreLastGoodThenTypedThenLearnedWithoutRepeats() {
        assertEquals(listOf("http://192.168.68.53", "http://pi.lan", "http://192.168.8.161"),
            candidateServers("http://pi.lan/", "http://192.168.68.53", listOf("http://pi.lan", "http://192.168.68.53", "http://192.168.8.161")))
    }

    @Test fun candidatesDropJunkAndAreCapped() {
        val learned = (1..20).map { "http://10.0.0.$it" } + listOf("ftp://x", "", "  ", "pi.lan")
        val got = candidateServers("http://pi.lan", null, learned)
        assertEquals(8, got.size); assertEquals("http://pi.lan", got[0])
        assertEquals(true, got.all { it.startsWith("http://") || it.startsWith("https://") })
    }

    @Test fun aBareAddressTypedInSettingsGetsHttpInFront() {
        assertEquals(listOf("http://192.168.68.53"), candidateServers("192.168.68.53", null, emptyList()))
        assertEquals(listOf("http://pi.lan"), candidateServers("pi.lan/", null, emptyList()))
    }

    @Test fun learnedAddressesMustBeOnAPrivateNetworkOrALocalName() {
        val learned = listOf("http://203.0.113.9", "http://192.168.68.53", "http://pi.lan", "http://raspberrypi.local", "http://example.com",
            "http://172.20.1.1", "http://172.32.0.1", "http://10.1.2.3:9200", "ftp://192.168.1.1")
        assertEquals(listOf("http://192.168.68.53", "http://pi.lan", "http://raspberrypi.local", "http://172.20.1.1", "http://10.1.2.3:9200"),
            mergeLearned(emptyList(), learned))
    }

    @Test fun whatYouTypeIsTriedWhateverItIs() {
        assertEquals(listOf("http://example.com"), candidateServers("http://example.com", null, emptyList()))
    }

    @Test fun anEmptyListFromThePiChangesNothing() {
        assertEquals(listOf("http://192.168.68.53"), mergeLearned(listOf("http://192.168.68.53"), emptyList()))
    }

    @Test fun learningTheSameListAgainWritesNothing() {
        class Counting : KeyValueStore { var puts = 0; val m = HashMap<String, String>()
            override fun get(k: String) = m[k]; override fun put(k: String, v: String) { puts++; m[k] = v } }
        val s = Counting(); val b = ServerBook({ "http://pi.lan" }, s)
        b.learn(listOf("http://192.168.68.53")); val after = s.puts
        b.learn(listOf("http://192.168.68.53")); b.learn(null)
        assertEquals(after, s.puts)
    }

    @Test fun aConnectionThatFailsMovesOnToTheNextAddress() {
        val tried = ArrayList<String>(); val good = ArrayList<String>()
        val r = tryInOrder(listOf("http://a", "http://b", "http://c"), { base -> tried.add(base); if (base == "http://c") PostResult(200, "ok".toByteArray()) else null }, { good.add(it) })
        assertEquals(listOf("http://a", "http://b", "http://c"), tried); assertEquals(listOf("http://c"), good); assertEquals(200, r!!.code)
    }

    @Test fun aServerThatAnswersAnErrorEndsTheRoundAndIsNotRemembered() {
        val tried = ArrayList<String>(); val good = ArrayList<String>()
        val r = tryInOrder(listOf("http://a", "http://b"), { base -> tried.add(base); PostResult(404, null) }, { good.add(it) })
        assertEquals(listOf("http://a"), tried); assertEquals(emptyList<String>(), good); assertEquals(404, r!!.code)
    }

    @Test fun aFailureAfterTheRequestWasSentDoesNotResendToTheOtherAddresses() {
        val tried = ArrayList<String>()
        val r = tryInOrder(listOf("http://a", "http://b"), { base -> tried.add(base); PostResult(-1, null) }, { })
        assertEquals(listOf("http://a"), tried); assertEquals(-1, r!!.code)
    }

    @Test fun whenNothingConnectsTheRoundGivesNothing() {
        assertNull(tryInOrder(listOf("http://a", "http://b"), { null }, { }))
    }

    @Test fun learnedAddressesReplaceTheOldOnesAndAnOldServerKeepsThem() {
        assertEquals(listOf("http://b.lan"), mergeLearned(listOf("http://a.lan"), listOf("http://b.lan")))
        assertEquals(listOf("http://a.lan"), mergeLearned(listOf("http://a.lan"), null))
        assertEquals(8, mergeLearned(emptyList(), (1..20).map { "http://10.0.0.$it" }).size)
    }

    @Test fun theBookStartsWithJustTheTypedAddress() {
        assertEquals(listOf("http://pi.lan"), ServerBook({ "http://pi.lan" }, FakeStore()).candidates())
    }

    @Test fun theAddressThatWorkedIsTriedFirstNextTime() {
        val b = ServerBook({ "http://pi.lan" }, FakeStore())
        b.learn(listOf("http://192.168.8.161", "http://192.168.68.53"))
        b.worked("http://192.168.68.53")
        assertEquals("http://192.168.68.53", b.candidates().first())
        assertEquals(true, b.candidates().containsAll(listOf("http://pi.lan", "http://192.168.8.161")))
    }

    @Test fun changingTheTypedAddressInSettingsBeatsAnOldLastGood() {
        var typed = "http://pi.lan"
        val b = ServerBook({ typed }, FakeStore())
        b.worked("http://192.168.68.53")
        typed = "http://10.1.1.1"
        assertEquals("http://10.1.1.1", b.candidates().first())
    }

    @Test fun aNetworkChangeForgetsTheLastGoodButNotWhatItLearned() {
        val b = ServerBook({ "http://pi.lan" }, FakeStore())
        b.learn(listOf("http://192.168.68.53")); b.worked("http://192.168.68.53")
        b.networkChanged()
        assertEquals("http://pi.lan", b.candidates().first())
        assertEquals(true, b.candidates().contains("http://192.168.68.53"))
    }

    @Test fun theBookIsRememberedInTheStore() {
        val s = FakeStore()
        ServerBook({ "http://pi.lan" }, s).apply { learn(listOf("http://192.168.68.53")); worked("http://192.168.68.53") }
        assertEquals("http://192.168.68.53", ServerBook({ "http://pi.lan" }, s).candidates().first())
    }

    @Test fun theGatewayIsReadFromTheLittleEndianIntAndropidGives() {
        // 192.168.43.1 as WifiManager.dhcpInfo.gateway reports it: the first byte is the lowest
        assertEquals("http://192.168.43.1:9200", candidateGatewayUrl(1 shl 24 or (43 shl 16) or (168 shl 8) or 192))
        assertEquals("http://10.97.4.254:9200", candidateGatewayUrl((254 shl 24) or (4 shl 16) or (97 shl 8) or 10))
        assertNull(candidateGatewayUrl(0))                                     // not on Wi-Fi
        assertNull(candidateGatewayUrl((8 shl 24) or (8 shl 16) or (8 shl 8) or 8))   // never a public address
    }

    @Test fun discoveredControlRoomsComeAfterTheTypedAddressAndBeforeWhatThePiTaughtUs() {
        assertEquals(listOf("http://pi.lan", "http://10.0.0.5:9200", "http://192.168.43.1:9200", "http://192.168.68.53"),
            candidateServers("http://pi.lan", null, listOf("http://192.168.68.53"), listOf("http://10.0.0.5:9200", "http://192.168.43.1:9200")))
    }

    @Test fun whatWorkedLastStillComesFirstAndDiscoveredOnesAreNotRepeated() {
        assertEquals(listOf("http://192.168.43.1:9200", "http://pi.lan"),
            candidateServers("http://pi.lan", "http://192.168.43.1:9200", emptyList(), listOf("http://192.168.43.1:9200", "http://8.8.8.8:9200")))
    }

    @Test fun theBookAsksTheFindersEachTime() {
        var found = listOf<String>()
        val b = ServerBook({ "http://pi.lan" }, FakeStore(), discovered = { found })
        assertEquals(listOf("http://pi.lan"), b.candidates())
        found = listOf("http://192.168.43.1:9200")
        assertEquals(listOf("http://pi.lan", "http://192.168.43.1:9200"), b.candidates())
    }

    @Test fun aPhoneThatIsAlsoTheControlRoomTalksOnlyToItself() {
        val s = FakeStore()
        val b = ServerBook({ "http://pi.lan" }, s, discovered = { listOf("http://192.168.43.1:9200") }, pinned = { "http://127.0.0.1:9200" })
        b.learn(listOf("http://192.168.68.53")); b.worked("http://192.168.68.53")
        assertEquals(listOf("http://127.0.0.1:9200"), b.candidates())
    }

    @Test fun nsdAnswersBecomeBaseUrls() {
        assertEquals("http://192.168.43.1:9200", nsdUrl("192.168.43.1", 9200))
        assertNull(nsdUrl("203.0.113.4", 9200)); assertNull(nsdUrl(null, 9200)); assertNull(nsdUrl("192.168.43.1", 0))
    }

    @Test fun noBuiltInNameMeansASavedOrLearnedOrFoundAddressIsUsed() {
        assertEquals(emptyList<String>(), candidateServers(RigService.DEFAULT_SERVER, null, emptyList()))
        assertEquals(listOf("http://192.168.8.161"), candidateServers(RigService.DEFAULT_SERVER, null, listOf("http://192.168.8.161")))
        assertEquals(listOf("http://192.168.43.1:9200"), candidateServers("", null, emptyList(), listOf("http://192.168.43.1:9200")))
        // a phone that saved an address keeps it
        assertEquals(listOf("http://pi.lan"), candidateServers("http://pi.lan", null, emptyList()))
    }
}
