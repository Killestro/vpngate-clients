package net.vpngate.tv.engine

/**
 * One VPNGate relay, the same fields the desktop client reads out of the feed.
 *
 * Everything except [latencyMs] comes from vpngate.net; the latency is what this
 * device measured itself with a TCP handshake to the relay's own port.
 */
data class Server(
    val ip: String,
    val hostname: String = "",
    val countryLong: String = "",
    val countryShort: String = "",
    val score: Int = 0,
    /** VPNGate's own historical average, from its vantage point. A hint only. */
    val pingMs: Int? = null,
    val speedBps: Long = 0,
    val sessions: Int = 0,
    val uptimeSeconds: Long = 0,
    val logType: String = "",
    val operator: String = "",
    /** base64 of the relay's own OpenVPN profile. Never cached to disk. */
    val ovpnBase64: String = "",
    val softEtherPort: Int? = null,
    val softEtherUdp: Boolean = false,
    /** Best of N TCP handshakes measured here, in milliseconds. */
    val latencyMs: Double? = null,
) {
    /** Port used for probing and for the OpenVPN profile. */
    val port: Int get() = softEtherPort ?: FALLBACK_PORT

    /** The feed's host table lists a SoftEther listener for this relay today. */
    val isPortKnown: Boolean get() = softEtherPort != null

    val speedMbps: Double get() = speedBps / 1_000_000.0

    val endpoint: String get() = "$ip:$port"

    val label: String get() = "$ip:$port $countryShort"

    val country: String get() = countryLong.ifBlank { countryShort }

    fun withLatency(ms: Double?): Server = copy(latencyMs = ms)

    /** Persisted feed rows: the profile blob is 1 MB per row and never cached. */
    fun toCacheRow(): String = listOf(
        ip, hostname, countryLong, countryShort, score, pingMs ?: -1, speedBps, sessions,
        uptimeSeconds, logType, operator, softEtherPort ?: -1, if (softEtherUdp) 1 else 0,
    ).joinToString(TAB) { it.toString().replace(REPLACEMENT_PROBLEM, " ") }

    companion object {
        const val FALLBACK_PORT = 443
        private const val TAB = "\t"
        private val REPLACEMENT_PROBLEM = Regex("[\\t\\r\\n]")

        fun fromCacheRow(row: String): Server? {
            val cells = row.split(TAB)
            if (cells.size < 13) return null
            val ip = cells[0]
            if (!Feed.isIpv4(ip)) return null
            fun int(index: Int, fallback: Int = 0): Int = cells[index].toIntOrNull() ?: fallback
            fun long(index: Int, fallback: Long = 0): Long = cells[index].toLongOrNull() ?: fallback
            return Server(
                ip = ip,
                hostname = cells[1],
                countryLong = cells[2],
                countryShort = cells[3],
                score = int(4),
                pingMs = int(5, -1).takeIf { it >= 0 },
                speedBps = long(6),
                sessions = int(7),
                uptimeSeconds = long(8),
                logType = cells[9],
                operator = cells[10],
                softEtherPort = int(11, -1).takeIf { it >= 0 },
                softEtherUdp = cells[12] == "1",
            )
        }
    }
}
