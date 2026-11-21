package org.videostreamer.app.hub

import org.junit.Assume.assumeTrue
import org.junit.Test
import java.net.InetAddress

/**
 * Not a check by itself: with HUB_SERVE_SECONDS set, it keeps a real HubServer up on HUB_SERVE_PORT (default 9200) so
 * tools/hub_contract.py can be pointed at it from outside the build container. Skipped in a normal test run.
 *
 *   docker run ... -p 9201:9200 -e HUB_SERVE_SECONDS=90 videostreamer-android gradle testDebugUnitTest --tests '*HubServeForContract*'
 *   python3 tools/hub_contract.py --server http://127.0.0.1:9201
 */
class HubServeForContractTest {
    @Test fun serveForTheContractScript() {
        val secs = System.getenv("HUB_SERVE_SECONDS")?.toLongOrNull()
        assumeTrue(secs != null && secs > 0)
        val port = System.getenv("HUB_SERVE_PORT")?.toIntOrNull() ?: 9200
        val server = HubServer(Hub(HubTest.MemStore()), port, InetAddress.getByName("0.0.0.0"))
        server.start()
        println("hub serving on $port for $secs s")
        try { Thread.sleep(secs!! * 1000) } finally { server.stop() }
    }
}
