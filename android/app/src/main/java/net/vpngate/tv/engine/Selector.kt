package net.vpngate.tv.engine

/**
 * Filters and ranking: pure functions over relay data, no I/O.
 *
 * The rules are the desktop client's, unchanged, so both clients pick the same
 * relay from the same feed.
 */
object Selector {

    fun normalizeCountry(value: String): String = value.trim().uppercase()

    fun matchesCountry(server: Server, wanted: String): Boolean {
        val target = normalizeCountry(wanted)
        if (target.isEmpty()) return false
        return target == normalizeCountry(server.countryShort) || target == normalizeCountry(server.countryLong)
    }

    /**
     * Step one: cheap, explainable filters.
     *
     * [blacklist] is an IP set; blocked relays are skipped here rather than
     * inside the connect loop so the UI never shows a relay it would refuse.
     */
    fun filter(
        servers: List<Server>,
        countries: List<String> = emptyList(),
        exclude: List<String> = emptyList(),
        minSpeedMbps: Double = 0.0,
        maxSessions: Int? = null,
        blacklist: (String) -> Boolean = { false },
        requirePort: Boolean = true,
    ): List<Server> {
        val wanted = countries.filter { it.isNotBlank() }
        val banned = exclude.filter { it.isNotBlank() }
        val minSpeedBps = (if (minSpeedMbps < 0) 0.0 else minSpeedMbps) * 1_000_000
        return servers.filter { server ->
            when {
                requirePort && !server.isPortKnown -> false
                wanted.isNotEmpty() && wanted.none { matchesCountry(server, it) } -> false
                banned.any { matchesCountry(server, it) } -> false
                server.speedBps < minSpeedBps -> false
                maxSessions != null && server.sessions > maxSessions -> false
                blacklist(server.ip) -> false
                else -> true
            }
        }
    }

    /**
     * Measured latency first, then port 443, then fewer sessions, then score.
     * Relays whose probes all failed sort last, ordered by the feed's own ping.
     */
    fun rank(candidates: List<Server>): List<Server> = candidates.sortedWith(
        compareBy<Server> { it.latencyMs == null }
            .thenBy { it.latencyMs ?: (it.pingMs?.toDouble() ?: 9999.0) }
            .thenByDescending { if (it.port == 443) 1 else 0 }
            .thenBy { it.sessions }
            .thenByDescending { it.score },
    )

    /** Table sorting for the Relays page ("latency" means the feed's ping here). */
    fun sortBy(servers: List<Server>, key: String): List<Server> = when (key.lowercase()) {
        "sessions" -> servers.sortedWith(compareBy<Server> { it.sessions }.thenByDescending { it.score })
        "latency" -> servers.sortedWith(
            compareBy<Server> { it.pingMs == null }.thenBy { it.pingMs ?: 9999 }.thenByDescending { it.score },
        )
        "speed" -> servers.sortedWith(compareByDescending<Server> { it.speedBps }.thenByDescending { it.score })
        "country" -> servers.sortedWith(compareBy<Server> { it.countryShort }.thenByDescending { it.score })
        else -> servers.sortedWith(
            compareByDescending<Server> { it.score }.thenBy { it.pingMs == null }.thenBy { it.pingMs ?: 9999 },
        )
    }

    data class Country(val short: String, val long: String, val count: Int)

    /** Country roster, biggest first — what the TV country picker lists. */
    fun countries(servers: List<Server>): List<Country> = servers
        .groupBy { it.countryShort }
        .map { (short, group) -> Country(short, group.first().countryLong, group.size) }
        .sortedWith(compareByDescending<Country> { it.count }.thenBy { it.short })
}
