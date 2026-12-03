package net.vpngate.tv.engine

import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit

/**
 * TCP probe of a relay's own port, concurrent, best of N handshakes.
 *
 * A handshake proves the relay is reachable from *this* device on the port we
 * are about to use; the feed's ping cannot, because it was measured somewhere
 * else.
 */
class Prober(
    private val timeoutMs: Int = 1500,
    private val attempts: Int = 2,
    private val workers: Int = 24,
) {

    fun tcpLatency(host: String, port: Int): Double? {
        var best: Double? = null
        repeat(attempts.coerceAtLeast(1)) {
            val started = System.nanoTime()
            val reachable = try {
                Socket().use { socket ->
                    socket.connect(InetSocketAddress(host, port), timeoutMs)
                    true
                }
            } catch (error: IOException) {
                false
            } catch (error: SecurityException) {
                false
            }
            if (!reachable) return@repeat
            val elapsed = (System.nanoTime() - started) / 1_000_000.0
            best = best?.let { minOf(it, elapsed) } ?: elapsed
        }
        return best
    }

    /**
     * Probe every relay, returning them all with [Server.latencyMs] filled in
     * (null means no handshake completed). [onResult] fires as each lands so the
     * Relays page can fill in live.
     */
    suspend fun probeAll(
        servers: List<Server>,
        onResult: (Server) -> Unit = {},
    ): List<Server> = coroutineScope {
        if (servers.isEmpty()) return@coroutineScope emptyList()
        val gate = Semaphore(workers.coerceAtLeast(1))
        servers.map { server ->
            async(Dispatchers.IO) {
                gate.withPermit {
                    val measured = server.withLatency(tcpLatency(server.ip, server.port))
                    onResult(measured)
                    measured
                }
            }
        }.awaitAll()
    }
}
