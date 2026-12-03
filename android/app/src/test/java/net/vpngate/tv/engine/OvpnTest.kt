package net.vpngate.tv.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class OvpnTest {

    private fun encode(text: String): String {
        // Encode through the same table decode() uses, so the test does not
        // depend on a platform-specific base64 implementation.
        val bytes = text.toByteArray(Charsets.UTF_8)
        val alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        val out = StringBuilder()
        var index = 0
        while (index < bytes.size) {
            val chunk = IntArray(3) { offset ->
                if (index + offset < bytes.size) bytes[index + offset].toInt() and 0xFF else 0
            }
            val length = minOf(3, bytes.size - index)
            val value = (chunk[0] shl 16) or (chunk[1] shl 8) or chunk[2]
            out.append(alphabet[(value shr 18) and 0x3F])
            out.append(alphabet[(value shr 12) and 0x3F])
            out.append(if (length > 1) alphabet[(value shr 6) and 0x3F] else '=')
            out.append(if (length > 2) alphabet[value and 0x3F] else '=')
            index += 3
        }
        return out.toString()
    }

    private val profile = """
        client
        dev tun
        proto tcp
        remote 203.0.113.9 1194
        resolv-retry infinite
        nobind
        cipher AES-128-CBC
        <ca>
        -----BEGIN CERTIFICATE-----
        AAAA
        -----END CERTIFICATE-----
        </ca>
        <auth-user-pass>
        vpn
        vpn
        </auth-user-pass>
    """.trimIndent()

    @Test
    fun `decodes a profile and recognises inline credentials`() {
        val decoded = Ovpn.decode(encode(profile))
        assertTrue(decoded!!.startsWith("client"))
        assertTrue(Ovpn.hasInlineAuth(decoded))
    }

    @Test
    fun `prepare pins the remote to the endpoint we probed`() {
        val server = Server(ip = "219.100.37.6", softEtherPort = 443)
        val prepared = Ovpn.prepare(server, encode(profile))!!
        assertTrue(prepared.contains("remote 219.100.37.6 443"))
        assertFalse(prepared.contains("203.0.113.9"))
        assertEquals(1, Regex("(?m)^remote ").findAll(prepared).count())
    }

    @Test
    fun `junk input decodes to null instead of a broken profile`() {
        assertNull(Ovpn.decode(""))
        assertNull(Ovpn.decode("not base64 ***"))
        assertNull(Ovpn.prepare(Server(ip = "1.1.1.1"), ""))
    }

    @Test
    fun `decode tolerates line-wrapped base64`() {
        val encoded = encode(profile)
        val wrapped = encoded.chunked(24).joinToString("\n")
        assertEquals(Ovpn.decode(encoded), Ovpn.decode(wrapped))
    }
}
