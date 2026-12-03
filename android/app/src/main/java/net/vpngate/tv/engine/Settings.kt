package net.vpngate.tv.engine

/**
 * Settings: the desktop `config.Settings` reduced to the knobs a TV needs.
 *
 * Two desktop keys do not carry over and are deliberately absent:
 * `block_ipv6` (the tunnel belongs to another app on Android, so this client
 * cannot rewrite routes; it reports IPv6 leaks instead of blocking them) and
 * `vpncmd_path` (there is no SoftEther client here).
 */
data class Settings(
    // Selection
    val preferredCountries: List<String> = emptyList(),
    val excludeCountries: List<String> = emptyList(),
    val minSpeedMbps: Double = 3.0,
    val maxSessions: Int = 200,

    // Probing
    val probeTimeoutMs: Int = 1500,
    val probeAttempts: Int = 2,
    val probeWorkers: Int = 24,

    // Feed
    val feedTtlSeconds: Long = 600,

    // Tunnel lifecycle
    val verifyAttempts: Int = 3,

    // Failover
    val blacklistTtlSeconds: Long = 900,
    val watchdogIntervalSeconds: Int = 10,
    val watchdogFailures: Int = 2,
    val refetchRounds: Int = 2,

    // Behaviour
    val stayConnected: Boolean = true,
    val startOnBoot: Boolean = false,
    val autoConnectOnLaunch: Boolean = false,
    /** Warn on the Overview when IPv6 leaves outside the tunnel. */
    val warnOnIpv6Leak: Boolean = true,
) {
    companion object {
        val DEFAULT = Settings()
    }
}
