package net.vpngate.tv.session

import net.vpngate.tv.engine.Server
import net.vpngate.tv.engine.TunnelVerifier
import net.vpngate.tv.engine.Verification
import net.vpngate.tv.net.Egress

/**
 * Verification from Android itself, not from the tunnel app's status text.
 *
 * Connected means: the OS reports a VPN transport, a public IPv4 could be read
 * *through that network*, and it differs from the pre-connect baseline. DNS and
 * IPv6 come along because they are where a tunnel leaks.
 */
class AndroidVerifier(
    private val egress: Egress,
    private val warnOnIpv6: Boolean = true,
) : TunnelVerifier {

    override suspend fun baseline(): String? = egress.publicIp(egress.physicalNetwork())

    override suspend fun inspect(server: Server, baseline: String?): Verification {
        val vpn = egress.vpnNetwork()
        val up = vpn != null
        val egressIp = if (vpn != null) egress.publicIp(vpn) else null
        val dns = if (vpn != null) egress.dnsServers(vpn) else emptyList()
        val leak = if (warnOnIpv6 && up) egress.ipv6PublicIp(egress.physicalNetwork()) else null

        val detail = buildString {
            append(if (up) "vpn transport up" else "no vpn transport")
            append(if (egressIp != null) ", egress $egressIp" else ", egress unknown")
            when {
                baseline == null || egressIp == null -> Unit
                egressIp == baseline -> append(", egress unchanged (baseline $baseline)")
                else -> append(", not the baseline ($baseline)")
            }
            if (leak != null) append(", IPv6 leaked ($leak)")
            if (dns.isNotEmpty()) append(", dns ${dns.joinToString("/")}")
        }

        return Verification(
            vpnTransportUp = up,
            egressIp = egressIp,
            baselineIp = baseline,
            dnsServers = dns,
            ipv6Leak = if (leak != null) true else if (up) false else null,
            detail = detail,
        )
    }
}
