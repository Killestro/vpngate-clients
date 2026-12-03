package net.vpngate.tv.data

import android.content.Context
import java.io.File
import net.vpngate.tv.engine.Feed
import net.vpngate.tv.engine.Server
import net.vpngate.tv.engine.Settings
import net.vpngate.tv.net.Http

class FeedException(message: String) : Exception(message)

/**
 * Discover relays the same way the desktop client does: the CSV for everything
 * but the port, the HTML host table for `TCP: 443`, joined on IP.
 *
 * Both sources are cached in `filesDir`, the raw CSV included. Keeping the CSV
 * (rather than parsed rows) is what lets a cached feed still carry each relay's
 * OpenVPN profile, so a TV that just woke up without internet can still show
 * what it knows and connect the moment the network returns.
 */
class FeedRepository(private val context: Context, private val prefs: Prefs) {

    data class Discovery(
        val servers: List<Server>,
        val fetchedAt: Long,
        val source: String,
        val warnings: List<String>,
    ) {
        val ageSeconds: Long get() = ((System.currentTimeMillis() - fetchedAt) / 1000).coerceAtLeast(0)
        val ported: Int get() = servers.count { it.isPortKnown }
    }

    suspend fun discover(refresh: Boolean, settings: Settings): Discovery {
        val cached = readCache()
        if (!refresh && cached != null && cached.ageSeconds <= settings.feedTtlSeconds) {
            return cached.copy(source = "cache")
        }

        val warnings = ArrayList<String>()
        var csvText = ""
        for (url in listOf(CSV_URL, CSV_MIRROR_URL)) {
            try {
                csvText = Http.text(url)
                break
            } catch (error: Exception) {
                warnings += "CSV source failed: $url (${error.message})"
            }
        }
        if (csvText.isBlank()) {
            return cached ?: throw FeedException(warnings.joinToString("; ").ifEmpty { "no CSV source reachable" })
        }

        val servers = Feed.parseCsv(csvText)
        if (servers.isEmpty()) {
            return cached ?: throw FeedException("feed parsed to zero relays")
        }

        val ports = try {
            Feed.parsePorts(Http.text(HTML_URL))
        } catch (error: Exception) {
            warnings += "HTML host table failed: ${error.message}"
            emptyMap()
        }

        val joined = Feed.joinPorts(servers, ports)
        warnings += joined.warnings
        val fetchedAt = System.currentTimeMillis()
        writeCache(csvText, joined.servers)
        return Discovery(joined.servers, fetchedAt, "live", warnings)
    }

    // -- cache -----------------------------------------------------------

    private fun csvFile() = File(context.filesDir, "feed.csv")

    private fun portsFile() = File(context.filesDir, "feed.ports")

    private fun readCache(): Discovery? {
        val csv = csvFile()
        if (!csv.exists()) return null
        val fetchedAt = prefs.feedFetchedAt
        if (fetchedAt <= 0) return null
        val servers = try {
            Feed.parseCsv(csv.readText())
        } catch (error: Exception) {
            return null
        }
        if (servers.isEmpty()) return null

        val ports = HashMap<String, Feed.PortInfo>()
        try {
            if (portsFile().exists()) {
                for (line in portsFile().readLines()) {
                    val cells = line.split('\t')
                    if (cells.size < 2) continue
                    val port = cells[1].toIntOrNull() ?: continue
                    ports[cells[0]] = Feed.PortInfo(port, cells.getOrNull(2) == "1")
                }
            }
        } catch (error: Exception) {
            // A damaged port table is survivable: join falls back to 443.
        }
        val joined = Feed.joinPorts(servers, ports)
        return Discovery(joined.servers, fetchedAt, "cache", joined.warnings)
    }

    private fun writeCache(csvText: String, servers: List<Server>) {
        try {
            csvFile().writeText(csvText)
            portsFile().writeText(
                servers.filter { it.isPortKnown }
                    .joinToString("\n") { "${it.ip}\t${it.softEtherPort}\t${if (it.softEtherUdp) 1 else 0}" },
            )
            prefs.feedFetchedAt = System.currentTimeMillis()
        } catch (error: Exception) {
            // Cache writes are an optimisation; the live feed still works.
        }
    }

    private companion object {
        const val CSV_URL = "https://www.vpngate.net/api/iphone/"
        const val CSV_MIRROR_URL =
            "https://cdn.jsdelivr.net/gh/GeorgeXie2333/vpngate-list-mirror@latest/data/vpngate.csv"
        const val HTML_URL = "https://www.vpngate.net/en/"
    }
}
