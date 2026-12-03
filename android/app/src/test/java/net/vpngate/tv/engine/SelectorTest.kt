package net.vpngate.tv.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SelectorTest {

    private fun relay(
        ip: String,
        country: String = "JP",
        speedMbps: Double = 10.0,
        sessions: Int = 10,
        port: Int? = 443,
        score: Int = 100,
        latency: Double? = null,
    ) = Server(
        ip = ip,
        countryShort = country,
        speedBps = (speedMbps * 1_000_000).toLong(),
        sessions = sessions,
        softEtherPort = port,
        score = score,
        latencyMs = latency,
    )

    @Test
    fun `country match accepts short and long names`() {
        val server = relay("1.1.1.1", country = "JP").copy(countryLong = "Japan")
        assertTrue(Selector.matchesCountry(server, "jp"))
        assertTrue(Selector.matchesCountry(server, "JAPAN"))
        assertFalse(Selector.matchesCountry(server, "KR"))
    }

    @Test
    fun `filter keeps the cheap rules explicit`() {
        val servers = listOf(
            relay("1.1.1.1"),
            relay("2.2.2.2", country = "KR"),
            relay("3.3.3.3", speedMbps = 0.5),
            relay("4.4.4.4", sessions = 900),
            relay("5.5.5.5", port = null),
            relay("6.6.6.6"),
        )
        val kept = Selector.filter(
            servers,
            countries = listOf("JP"),
            minSpeedMbps = 3.0,
            maxSessions = 200,
            blacklist = { it == "6.6.6.6" },
        )
        assertEquals(listOf("1.1.1.1"), kept.map { it.ip })
    }

    @Test
    fun `rank prefers measured latency then port 443`() {
        val ranked = Selector.rank(
            listOf(
                relay("1.1.1.1", latency = 80.0, port = 443),
                relay("2.2.2.2", latency = 20.0, port = 1194),
                relay("3.3.3.3", latency = null, score = 9000),
            ),
        )
        assertEquals(listOf("2.2.2.2", "1.1.1.1", "3.3.3.3"), ranked.map { it.ip })
    }

    @Test
    fun `country roster is biggest first`() {
        val roster = Selector.countries(
            listOf(relay("1.1.1.1", "JP"), relay("2.2.2.2", "JP"), relay("3.3.3.3", "KR")),
        )
        assertEquals("JP", roster[0].short)
        assertEquals(2, roster[0].count)
        assertEquals("KR", roster[1].short)
    }
}
