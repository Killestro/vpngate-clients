package net.vpngate.tv.engine

/**
 * Parses the two VPNGate sources and joins them on IP.
 *
 * * CSV (`api/iphone`) — everything except the SoftEther port: country, score,
 *   speed, sessions, the base64 OpenVPN profile.
 * * HTML (`/en/`) — the host table, the only place `TCP: 443` is published.
 *
 * Both feeds are dirty in the same ways the desktop client documents: a
 * `*vpn_servers` marker, a `#`-prefixed header, quoted operators containing a
 * comma, `Ping` sometimes literally `-`, and a trailing `*`.
 */
object Feed {

    private val IPV4 = Regex("^\\d{1,3}(?:\\.\\d{1,3}){3}$")
    private val ROW = Regex("<tr\\b[^>]*>(.*?)</tr>", setOf(RegexOption.DOT_MATCHES_ALL, RegexOption.IGNORE_CASE))
    private val CELL = Regex("<td\\b[^>]*>(.*?)</td>", setOf(RegexOption.DOT_MATCHES_ALL, RegexOption.IGNORE_CASE))
    private val TCP = Regex("TCP:\\s*(\\d{1,5})", RegexOption.IGNORE_CASE)
    private val IP_IN_ROW = Regex("ip=(\\d{1,3}(?:\\.\\d{1,3}){3})")

    data class PortInfo(val port: Int, val udp: Boolean)

    fun isIpv4(value: String): Boolean = IPV4.matches(value)

    /** Parse the CSV body. Unknown rows, junk IPs and blank lines are skipped. */
    fun parseCsv(text: String): List<Server> {
        val servers = ArrayList<Server>(256)
        var header: List<String>? = null
        for (row in Csv.rows(text.removePrefix("\uFEFF"))) {
            if (row.isEmpty() || row.all { it.isBlank() }) continue
            val first = row[0].trim()
            if (first.startsWith("*")) {
                if (first == "*vpn_servers") continue
                break // the "*" terminator
            }
            if (first.startsWith("#")) {
                header = row.map { it.removePrefix("#").trim() }
                continue
            }
            val keys = header ?: continue
            val record = HashMap<String, String>(keys.size)
            keys.forEachIndexed { index, key -> record[key] = row.getOrElse(index) { "" }.trim() }
            val ip = record["IP"].orEmpty()
            if (!isIpv4(ip)) continue
            servers += Server(
                ip = ip,
                hostname = record["HostName"].orEmpty(),
                countryLong = record["CountryLong"].orEmpty(),
                countryShort = record["CountryShort"].orEmpty(),
                score = record["Score"]?.toIntOrNull() ?: 0,
                pingMs = record["Ping"]?.toIntOrNull(),
                speedBps = record["Speed"]?.toLongOrNull() ?: 0L,
                sessions = record["NumVpnSessions"]?.toIntOrNull() ?: 0,
                uptimeSeconds = record["Uptime"]?.toLongOrNull() ?: 0L,
                logType = record["LogType"].orEmpty(),
                operator = record["Operator"].orEmpty(),
                ovpnBase64 = record["OpenVPN_ConfigData_Base64"].orEmpty(),
            )
        }
        return servers
    }

    /**
     * Map server IP -> SoftEther listener from the HTML host table.
     *
     * A row that offers SSL-VPN has a cell anchored on `howto_softether.aspx`
     * followed by `TCP: 443` and optionally `UDP: Supported`. The same row also
     * carries the OpenVPN link with its own `tcp=` parameter, so the port is
     * read only from the SoftEther cell.
     */
    fun parsePorts(html: String): Map<String, PortInfo> {
        val ports = HashMap<String, PortInfo>(256)
        for (rowMatch in ROW.findAll(html)) {
            val row = rowMatch.groupValues[1]
            val ip = IP_IN_ROW.find(row)?.groupValues?.get(1) ?: continue
            for (cell in CELL.findAll(row).map { it.groupValues[1] }) {
                if (!cell.contains("howto_softether.aspx")) continue
                val port = TCP.find(cell)?.groupValues?.get(1)?.toIntOrNull() ?: continue
                ports[ip] = PortInfo(port, cell.contains("UDP: Supported"))
                break
            }
        }
        return ports
    }

    data class Join(val servers: List<Server>, val warnings: List<String>)

    /** Attach SoftEther ports; a node without one does not offer SSL-VPN today. */
    fun joinPorts(servers: List<Server>, ports: Map<String, PortInfo>): Join {
        if (ports.isEmpty()) {
            return Join(
                servers.map { it.copy(softEtherPort = Server.FALLBACK_PORT) },
                listOf("HTML host table unavailable: assuming port ${Server.FALLBACK_PORT} for every node"),
            )
        }
        var supported = 0
        val joined = servers.map { server ->
            val info = ports[server.ip] ?: return@map server.copy(softEtherPort = null)
            supported++
            server.copy(softEtherPort = info.port, softEtherUdp = info.udp)
        }
        if (supported == 0) {
            return Join(
                servers.map { it.copy(softEtherPort = Server.FALLBACK_PORT) },
                listOf("HTML host table had no SoftEther rows: assuming port ${Server.FALLBACK_PORT}"),
            )
        }
        return Join(joined, emptyList())
    }
}

/** RFC 4180-ish reader: quoted cells may contain commas, quotes and newlines. */
internal object Csv {
    fun rows(text: String): List<List<String>> {
        val rows = ArrayList<List<String>>()
        var cells = ArrayList<String>()
        val cell = StringBuilder()
        var quoted = false
        var index = 0
        while (index < text.length) {
            val ch = text[index]
            when {
                quoted && ch == '"' && index + 1 < text.length && text[index + 1] == '"' -> {
                    cell.append('"')
                    index++
                }
                ch == '"' -> quoted = !quoted
                !quoted && ch == ',' -> {
                    cells.add(cell.toString())
                    cell.setLength(0)
                }
                !quoted && (ch == '\n' || ch == '\r') -> {
                    if (ch == '\r' && index + 1 < text.length && text[index + 1] == '\n') index++
                    cells.add(cell.toString())
                    cell.setLength(0)
                    rows.add(cells)
                    cells = ArrayList()
                }
                else -> cell.append(ch)
            }
            index++
        }
        if (cell.isNotEmpty() || cells.isNotEmpty()) {
            cells.add(cell.toString())
            rows.add(cells)
        }
        return rows
    }
}
