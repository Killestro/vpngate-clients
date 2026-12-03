package net.vpngate.tv.engine

import java.net.InetAddress
import java.net.ServerSocket
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ProbeTest {

    @Test
    fun `measures a listener and reports a closed port as unreachable`() {
        val listener = ServerSocket(0, 8, InetAddress.getLoopbackAddress())
        try {
            val prober = Prober(timeoutMs = 800, attempts = 2, workers = 4)
            val open = prober.tcpLatency("127.0.0.1", listener.localPort)
            assertNotNull(open)
            assertTrue(open!! >= 0.0)

            val closed = ServerSocket(0, 1, InetAddress.getLoopbackAddress())
            val deadPort = closed.localPort
            closed.close()
            assertNull(prober.tcpLatency("127.0.0.1", deadPort))
        } finally {
            listener.close()
        }
    }

    @Test
    fun `probeAll fills every relay in and counts the reachable ones`() = runBlocking {
        val listener = ServerSocket(0, 8, InetAddress.getLoopbackAddress())
        try {
            val prober = Prober(timeoutMs = 800, attempts = 1, workers = 4)
            val live = Server(ip = "127.0.0.1", softEtherPort = listener.localPort)
            val dead = Server(ip = "127.0.0.1", softEtherPort = 1)
            val seen = mutableListOf<String>()
            val result = prober.probeAll(listOf(live, dead)) { seen += it.ip }

            assertEquals(2, result.size)
            assertEquals(2, seen.size)
            assertNotNull(result[0].latencyMs)
            assertNull(result[1].latencyMs)
        } finally {
            listener.close()
        }
    }
}
