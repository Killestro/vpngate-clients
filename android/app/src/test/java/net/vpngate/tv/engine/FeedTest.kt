package net.vpngate.tv.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The feed is dirty on purpose; these are the shapes seen in the live CSV.
 */
class FeedTest {

    private val csv = """
        *vpn_servers
        #HostName,IP,Score,Ping,Speed,CountryLong,CountryShort,NumVpnSessions,Uptime,TotalUsers,TotalTraffic,LogType,Operator,Message,OpenVPN_ConfigData_Base64
        public-vpn-207,219.100.37.6,1669,12,82469472,Japan,JP,24,123456789,7906,123Mbps,2weeks,"SoftEther, Inc.",,Y2xpZW50CmRldiB0dW4=
        10.1.2,not-an-ip,1,1,1,Nowhere,NO,1,1,1,1,1,,,AAAA
        public-vpn-208,219.100.37.31,-, - ,1024000,Korea Republic of,KR,3,55,10,1,1,ops,,,
        *
    """.trimIndent()

    @Test
    fun `parses rows past the markers and the dirty cells`() {
        val servers = Feed.parseCsv(csv)
        assertEquals(2, servers.size)

        val japan = servers[0]
        assertEquals("219.100.37.6", japan.ip)
        assertEquals("JP", japan.countryShort)
        assertEquals(12, japan.pingMs)
        assertEquals(82_469_472L, japan.speedBps)
        assertEquals("SoftEther, Inc.", japan.operator) // quoted cell kept its comma
        assertEquals("Y2xpZW50CmRldiB0dW4=", japan.ovpnBase64)

        val korea = servers[1]
        assertNull(korea.pingMs) // "-" is not a measurement
        assertEquals(0, korea.score) // "-" is not a score either
    }

    @Test
    fun `rejects a bad ip and a junk score`() {
        val servers = Feed.parseCsv(csv)
        assertTrue(servers.none { it.ip == "not-an-ip" })
        assertEquals(0, servers[1].score)
    }

    @Test
    fun `parses softether ports from the host table`() {
        val html = """
            <tr><td><a href="/en/do_openvpn.aspx?ip=219.100.37.6&tcp=1194&udp=1119">OpenVPN</a></td>
                <td><a href="/en/howto_softether.aspx">SSL-VPN</a> TCP: 443 UDP: Supported</td></tr>
            <tr><td><a href="/en/do_openvpn.aspx?ip=1.2.3.4&tcp=1194">OpenVPN</a></td></tr>
        """.trimIndent()
        val ports = Feed.parsePorts(html)
        assertEquals(1, ports.size)
        val info = ports["219.100.37.6"]
        assertNotNull(info)
        assertEquals(443, info!!.port) // from the SoftEther cell, not the openvpn tcp= param
        assertTrue(info.udp)
    }

    @Test
    fun `join marks nodes without an ssl-vpn cell as portless`() {
        val servers = listOf(Server(ip = "219.100.37.6"), Server(ip = "5.6.7.8"))
        val join = Feed.joinPorts(servers, mapOf("219.100.37.6" to Feed.PortInfo(443, true)))
        assertEquals(443, join.servers[0].softEtherPort)
        assertNull(join.servers[1].softEtherPort)
        assertTrue(join.warnings.isEmpty())
    }

    @Test
    fun `an empty host table falls back to 443 with a warning`() {
        val join = Feed.joinPorts(listOf(Server(ip = "219.100.37.6")), emptyMap())
        assertEquals(Server.FALLBACK_PORT, join.servers[0].softEtherPort)
        assertEquals(1, join.warnings.size)
    }

    @Test
    fun `cache rows round-trip without the profile blob`() {
        val server = Server(
            ip = "219.100.37.6", hostname = "h", countryLong = "Japan", countryShort = "JP",
            score = 12, pingMs = null, speedBps = 1024, sessions = 4, uptimeSeconds = 9,
            logType = "2weeks", operator = "ops", softEtherPort = 443, softEtherUdp = true,
            ovpnBase64 = "AAAA",
        )
        val restored = Server.fromCacheRow(server.toCacheRow())
        assertNotNull(restored)
        assertEquals(server.copy(ovpnBase64 = ""), restored)
    }
}
