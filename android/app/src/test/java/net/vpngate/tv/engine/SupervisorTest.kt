package net.vpngate.tv.engine

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The supervisor's promises, checked with a fake backend and a fake verifier:
 * it moves on from a relay that will not come up, it fails over when the tunnel
 * dies, and a user stop leaves a working tunnel alone.
 */
class SupervisorTest {

    private val japan = Server(ip = "219.100.37.6", countryShort = "JP", softEtherPort = 443)
    private val korea = Server(ip = "175.223.1.1", countryShort = "KR", softEtherPort = 443)

    private class FakeBackend(private val refuse: Set<String> = emptySet()) : TunnelBackend {
        override val label = "fake"
        val connected = mutableListOf<String>()
        var disconnects = 0

        override suspend fun connect(server: Server, config: String) {
            if (server.ip in refuse) throw TunnelException("relay refused the handshake")
            connected += server.ip
        }

        override suspend fun disconnect() {
            disconnects++
        }
    }

    private class FakeVerifier : TunnelVerifier {
        val dead = mutableSetOf<String>()
        var inspections = 0

        override suspend fun baseline(): String? = "203.0.113.1"

        override suspend fun inspect(server: Server, baseline: String?): Verification {
            inspections++
            return if (server.ip in dead) {
                Verification(false, null, baseline, emptyList(), null, "no VPN transport")
            } else {
                Verification(true, "219.100.99.9", baseline, listOf("10.234.254.254"), false, "vpn up, egress changed")
            }
        }
    }

    private fun settings() = Settings.DEFAULT.copy(
        watchdogIntervalSeconds = 1,
        watchdogFailures = 1,
        verifyAttempts = 1,
        refetchRounds = 0,
    )

    /**
     * Builds a supervisor whose [sleep] hook can stop it after a number of ticks,
     * so each test exercises a different point in the loop.
     */
    private fun runFor(
        backend: FakeBackend,
        verifier: FakeVerifier,
        blacklist: Blacklist,
        nodes: List<Server>,
        onTick: (Int) -> Unit,
        stopAfter: Int? = null,
    ): Supervisor {
        var stop: (() -> Unit)? = null
        var ticks = 0
        val supervisor = Supervisor(
            settings = settings(),
            backend = backend,
            verifier = verifier,
            blacklist = blacklist,
            candidates = { nodes },
            configFor = { "client\ndev tun\nremote ${it.ip} ${it.port}\n" },
            log = {},
            clock = { 0 },
            sleep = {
                ticks++
                onTick(ticks)
                if (stopAfter != null && ticks >= stopAfter) stop?.invoke()
            },
            verifyDelay = {},
        )
        stop = { supervisor.requestStop() }
        runBlocking { supervisor.run() }
        return supervisor
    }

    @Test
    fun `skips a relay that will not connect and uses the next one`() {
        val backend = FakeBackend(refuse = setOf(japan.ip))
        val verifier = FakeVerifier()
        val blacklist = Blacklist(clock = { 0 })

        val supervisor = runFor(backend, verifier, blacklist, listOf(japan, korea), onTick = {}, stopAfter = 2)

        assertEquals(listOf(korea.ip), backend.connected)
        assertTrue(blacklist.contains(japan.ip))
        assertEquals(0, supervisor.failovers)
        assertEquals(2, supervisor.attempts)
    }

    @Test
    fun `a relay that connects but never verifies is blacklisted`() {
        val backend = FakeBackend()
        val verifier = FakeVerifier().apply { dead += japan.ip }
        val blacklist = Blacklist(clock = { 0 })

        val supervisor = runFor(backend, verifier, blacklist, listOf(japan), onTick = {})

        assertTrue(blacklist.contains(japan.ip))
        assertTrue("expected a stop, got ${supervisor.state.value}", supervisor.state.value is SessionState.Stopped)
        assertEquals(1, supervisor.attempts)
        assertEquals(0, supervisor.failovers)
    }

    @Test
    fun `losing the tunnel fails over to the next relay`() {
        val backend = FakeBackend()
        val verifier = FakeVerifier()
        val blacklist = Blacklist(clock = { 0 })

        val supervisor = runFor(
            backend = backend,
            verifier = verifier,
            blacklist = blacklist,
            nodes = listOf(japan, korea),
            onTick = { ticks -> if (ticks == 1) verifier.dead += japan.ip },
            stopAfter = 3,
        )

        assertEquals(listOf(japan.ip, korea.ip), backend.connected)
        assertEquals(1, supervisor.failovers)
        assertTrue(blacklist.contains(japan.ip))
        assertTrue("the lost relay must be torn down", backend.disconnects >= 1)
    }

    @Test
    fun `a user stop leaves a healthy tunnel alone`() {
        val backend = FakeBackend()
        val verifier = FakeVerifier()

        val supervisor = runFor(backend, verifier, Blacklist(clock = { 0 }), listOf(japan), onTick = {}, stopAfter = 3)

        assertEquals(0, backend.disconnects)
        assertFalse(backend.connected.isEmpty())
        assertTrue(supervisor.state.value is SessionState.Stopped)
    }

    @Test
    fun `disconnect tears the tunnel down`() {
        val backend = FakeBackend()
        val supervisor = Supervisor(
            settings = settings(),
            backend = backend,
            verifier = FakeVerifier(),
            blacklist = Blacklist(clock = { 0 }),
            candidates = { listOf(japan) },
            configFor = { "client\n" },
            log = {},
            sleep = {},
            verifyDelay = {},
        )
        runBlocking { supervisor.disconnect() }
        assertEquals(1, backend.disconnects)
        assertTrue(supervisor.state.value is SessionState.Stopped)
    }
}
