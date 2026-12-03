package net.vpngate.tv.engine

import java.util.ArrayDeque
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * The one seam between the brain and the tunnel.
 *
 * On Windows the desktop client implements this with SoftEther + `vpncmd`. On
 * Android there is no local SoftEther client, so the TV app implements it over
 * the documented external API of OpenVPN for Android (see
 * `tunnel.OpenVpnForAndroidBackend`). Everything above this interface is
 * platform independent and unit-tested on the JVM.
 */
interface TunnelBackend {
    val label: String

    /** Establish a tunnel to [server] using [config] (an inline .ovpn profile). */
    suspend fun connect(server: Server, config: String)

    /** Idempotent teardown. Must not throw when no tunnel is up. */
    suspend fun disconnect()
}

class TunnelException(message: String, cause: Throwable? = null) : Exception(message, cause)

/**
 * Connection facts read from the operating system, never from the tunnel app's
 * own status text — the same rule the desktop client follows with `vpncmd`.
 */
data class Verification(
    val vpnTransportUp: Boolean,
    val egressIp: String?,
    val baselineIp: String?,
    val dnsServers: List<String> = emptyList(),
    val ipv6Leak: Boolean? = null,
    val detail: String = "",
) {
    /**
     * Connected means three facts: the OS reports a VPN transport, a public IP
     * could be read through it, and that IP is not the pre-connect one.
     * VPNGate exits through a shared NAT pool, so the egress never has to
     * match the relay's own address.
     */
    val ok: Boolean
        get() = vpnTransportUp && egressIp != null && (baselineIp == null || egressIp != baselineIp)
}

interface TunnelVerifier {
    /** Public IP before any tunnel exists, or null when it cannot be read. */
    suspend fun baseline(): String?

    /** Snapshot from the OS. Read-only and cheap enough to poll. */
    suspend fun inspect(server: Server, baseline: String?): Verification
}

sealed class SessionState {
    data object Idle : SessionState()

    data class Connecting(val server: Server, val attempt: Int) : SessionState()

    data class Connected(
        val server: Server,
        val verification: Verification,
        val sinceMillis: Long,
        val failovers: Int,
    ) : SessionState()

    /** A relay failed and the supervisor moved on to the next candidate. */
    data class Retrying(val server: Server, val reason: String, val attempt: Int) : SessionState()

    data class Stopped(val reason: String) : SessionState()
}

/**
 * Connect, verify, watch, fail over — the desktop supervisor's state machine.
 *
 * * Every check reads the OS through [TunnelVerifier]; the backend's opinion is
 *   never trusted.
 * * [Settings.watchdogFailures] consecutive bad checks blacklist the relay,
 *   tear the tunnel down and move to the next candidate.
 * * When a sweep runs dry the feed is refetched ([Settings.refetchRounds]),
 *   then the run ends with a reason instead of spinning forever.
 * * A stop request leaves a working tunnel alone: on a TV, quitting the app is
 *   not the same as disconnecting.
 */
class Supervisor(
    private val settings: Settings,
    private val backend: TunnelBackend,
    private val verifier: TunnelVerifier,
    private val blacklist: Blacklist,
    private val candidates: suspend (refresh: Boolean) -> List<Server>,
    private val configFor: (Server) -> String?,
    private val log: (String) -> Unit = {},
    private val clock: () -> Long = { System.currentTimeMillis() },
    private val sleep: suspend (Long) -> Unit = { delay(it) },
    private val verifyDelay: suspend () -> Unit = { delay(2_000) },
) {
    private val _state = MutableStateFlow<SessionState>(SessionState.Idle)
    val state: StateFlow<SessionState> = _state.asStateFlow()

    private val stopRequested = AtomicBoolean(false)

    var attempts: Int = 0
        private set
    var failovers: Int = 0
        private set
    var startedAt: Long = 0
        private set

    fun requestStop() {
        stopRequested.set(true)
    }

    suspend fun run() {
        var rounds = 0
        var pending = ArrayDeque<Server>()
        var baseline: String? = null

        while (true) {
            if (stopRequested.get()) {
                log("watchdog: stop requested; tunnel left up")
                _state.value = SessionState.Stopped("stopped by the user")
                return
            }

            if (pending.isEmpty()) {
                if (rounds > settings.refetchRounds) {
                    stop("no usable relay after $rounds sweep(s)")
                    return
                }
                val refresh = rounds > 0
                rounds++
                val fresh = try {
                    candidates(refresh)
                } catch (error: Exception) {
                    log("watchdog: candidate fetch failed: ${error.message}")
                    sleep(10_000)
                    emptyList()
                }
                val usable = Selector.rank(fresh).filterNot { blacklist.contains(it.ip) }
                pending = ArrayDeque(usable)
                log("watchdog: sweep $rounds, ${pending.size} candidate(s)")
                if (pending.isEmpty() && rounds > settings.refetchRounds) {
                    stop("no usable relay after $rounds sweep(s)")
                    return
                }
                continue
            }

            val server = pending.removeFirst()
            if (blacklist.contains(server.ip)) continue

            val config = configFor(server)
            if (config == null) {
                blacklist.add(server.ip)
                log("watchdog: ${server.ip} has no OpenVPN profile in today's feed; skipping")
                continue
            }

            attempts++
            _state.value = SessionState.Connecting(server, attempts)
            if (baseline == null) {
                baseline = try {
                    verifier.baseline()
                } catch (error: Exception) {
                    log("watchdog: egress baseline failed: ${error.message}")
                    null
                }
            }

            try {
                backend.connect(server, config)
            } catch (error: Exception) {
                blacklist.add(server.ip)
                log("watchdog: connect ${server.ip} failed: ${error.message}")
                _state.value = SessionState.Retrying(server, error.message ?: "connect failed", attempts)
                continue
            }

            val verification = awaitVerified(server, baseline)
            if (!verification.ok) {
                quietly { backend.disconnect() }
                blacklist.add(server.ip)
                log("watchdog: ${server.ip} connected but not verified: ${verification.detail}")
                _state.value = SessionState.Retrying(server, "not verified: ${verification.detail}", attempts)
                continue
            }

            startedAt = clock()
            _state.value = SessionState.Connected(server, verification, startedAt, failovers)
            log("watchdog: watching ${server.label} (${verification.detail})")

            if (!watch(server, baseline)) {
                // Stopped by the user: publish it, but leave the tunnel alone.
                log("watchdog: stop requested; tunnel left up")
                _state.value = SessionState.Stopped("stopped by the user")
                return
            }

            failovers++
            blacklist.add(server.ip)
            quietly { backend.disconnect() }
            log("watchdog: dropped ${server.ip}; failover #$failovers")
        }
    }

    /** Tear the tunnel down without running the loop, for a user Disconnect. */
    suspend fun disconnect() {
        requestStop()
        quietly { backend.disconnect() }
        _state.value = SessionState.Stopped("disconnected by the user")
    }

    private suspend fun awaitVerified(server: Server, baseline: String?): Verification {
        val tries = settings.verifyAttempts.coerceAtLeast(1)
        var verification = inspect(server, baseline)
        var attempt = 1
        while (!verification.ok && attempt < tries) {
            attempt++
            verifyDelay()
            verification = inspect(server, baseline)
        }
        return verification
    }

    private suspend fun inspect(server: Server, baseline: String?): Verification = try {
        verifier.inspect(server, baseline)
    } catch (error: Exception) {
        Verification(false, null, baseline, detail = "inspect failed: ${error.message}")
    }

    /** False means "stopped by the user"; true means the tunnel was lost. */
    private suspend fun watch(server: Server, baseline: String?): Boolean {
        var failures = 0
        val needed = settings.watchdogFailures.coerceAtLeast(1)
        val intervalMs = settings.watchdogIntervalSeconds.coerceAtLeast(1) * 1000L
        val since = startedAt

        while (true) {
            sleep(intervalMs)
            if (stopRequested.get()) return false

            val snapshot = inspect(server, baseline)
            if (snapshot.ok) {
                if (failures > 0) log("watchdog: recovered after $failures failed check(s)")
                failures = 0
                _state.value = SessionState.Connected(server, snapshot, since, failovers)
                continue
            }

            failures++
            log("watchdog: check $failures/$needed failed: ${snapshot.detail}")
            if (failures >= needed) return true
        }
    }

    private fun stop(reason: String) {
        log("watchdog: $reason")
        _state.value = SessionState.Stopped(reason)
    }

    /** A teardown failure must never take the loop down with it. */
    private suspend fun quietly(block: suspend () -> Unit) {
        try {
            block()
        } catch (_: Exception) {
        }
    }
}
