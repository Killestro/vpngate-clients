package net.vpngate.tv.net

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import java.net.HttpURLConnection
import java.net.URL
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * Reads the facts the desktop client reads from Windows, from Android instead:
 * which network the traffic leaves on, what public IP it exits as, which
 * resolvers the tunnel pushed, and whether IPv6 escapes outside it.
 *
 * Requests are pinned to a [Network] with `openConnection`, so "egress through
 * the VPN" is measured rather than assumed.
 */
class Egress(context: Context) {

    private val cm = context.applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager

    private val ipv4Urls = listOf("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com")
    private val ipv6Url = "https://api64.ipify.org"

    fun vpnNetwork(): Network? = networks().firstOrNull { network ->
        capabilities(network)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
    }

    fun physicalNetwork(): Network? = networks().firstOrNull { network ->
        val caps = capabilities(network) ?: return@firstOrNull false
        caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
            !caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) &&
            (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
                caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) ||
                caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR))
    }

    fun dnsServers(network: Network): List<String> = try {
        cm.getLinkProperties(network)?.dnsServers?.mapNotNull { it.hostAddress } ?: emptyList()
    } catch (error: Exception) {
        emptyList()
    }

    /** Public IPv4 egress on [network], or null when nothing answers. */
    suspend fun publicIp(network: Network?, timeoutMs: Int = 4_000): String? {
        for (url in ipv4Urls) {
            val answer = get(url, network, timeoutMs) ?: continue
            if (IPV4.matches(answer)) return answer
        }
        return null
    }

    /**
     * An IPv6 answer here means traffic left the device without crossing the
     * IPv4 tunnel — the SoftEther/VPNGate IPv6 hole, reported rather than fixed.
     */
    suspend fun ipv6PublicIp(network: Network?, timeoutMs: Int = 4_000): String? {
        val answer = get(ipv6Url, network, timeoutMs) ?: return null
        return if (IPV6.matches(answer)) answer else null
    }

    private fun networks(): List<Network> = try {
        cm.allNetworks.toList()
    } catch (error: Exception) {
        emptyList()
    }

    private fun capabilities(network: Network): NetworkCapabilities? = try {
        cm.getNetworkCapabilities(network)
    } catch (error: Exception) {
        null
    }

    private suspend fun get(url: String, network: Network?, timeoutMs: Int): String? =
        withContext(Dispatchers.IO) {
            var connection: HttpURLConnection? = null
            try {
                connection = ((if (network != null) network.openConnection(URL(url)) else URL(url).openConnection())
                    as HttpURLConnection).apply {
                    connectTimeout = timeoutMs
                    readTimeout = timeoutMs
                    setRequestProperty("User-Agent", Http.USER_AGENT)
                    instanceFollowRedirects = true
                }
                if (connection.responseCode !in 200..299) return@withContext null
                connection.inputStream.bufferedReader().use { it.readText() }.trim().split(Regex("\\s+")).firstOrNull()
            } catch (error: Exception) {
                null
            } finally {
                connection?.disconnect()
            }
        }

    private companion object {
        val IPV4 = Regex("^\\d{1,3}(?:\\.\\d{1,3}){3}$")
        val IPV6 = Regex("^[0-9a-fA-F:]{2,45}$")
    }
}
