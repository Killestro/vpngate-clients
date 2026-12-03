package net.vpngate.tv

import android.view.View
import android.widget.Button
import android.widget.TextView
import android.widget.Toast
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.launch
import net.vpngate.tv.net.Egress
import net.vpngate.tv.service.TunnelWatchdogService
import net.vpngate.tv.session.SessionController

/**
 * The page that answers "is this actually working": what the OS reports, whether
 * IPv6 escapes the tunnel, whether the OpenVPN client is installed and willing,
 * and the log the supervisor wrote.
 */
class DiagnosticsPage(private val activity: MainActivity) : Page {

    override val view: View = activity.findViewById(R.id.page_diagnostics)

    private val egress = Egress(activity)
    private val checks: TextView = view.findViewById(R.id.checks)
    private val leaks: TextView = view.findViewById(R.id.leaks)
    private val clientNote: TextView = view.findViewById(R.id.client_note)
    private val logView: TextView = view.findViewById(R.id.log)

    init {
        view.findViewById<Button>(R.id.run_checks).setOnClickListener { runChecks() }
        view.findViewById<Button>(R.id.run_leak).setOnClickListener { runLeakCheck() }
        view.findViewById<Button>(R.id.grant_access).setOnClickListener { requestAccess() }
        view.findViewById<Button>(R.id.grant_vpn).setOnClickListener { requestVpnPermission() }
        view.findViewById<Button>(R.id.disconnect_now).setOnClickListener {
            SessionController.disconnect()
            TunnelWatchdogService.stop(activity)
        }
        view.findViewById<Button>(R.id.clear_log).setOnClickListener { SessionController.clearLog() }

        activity.lifecycleScope.launch {
            activity.repeatOnLifecycle(Lifecycle.State.STARTED) {
                SessionController.log.collect { lines ->
                    // Newest first: a 12-line window is only useful at the bottom.
                    logView.text = lines.takeLast(12).reversed().joinToString("\n")
                }
            }
        }
    }

    override fun primaryFocusId(): Int = R.id.run_checks

    override fun onShown() {
        refreshClient()
    }

    private fun refreshClient() {
        val installed = SessionController.client().installed()
        clientNote.text = activity.getString(
            if (installed) R.string.diag_client_ready else R.string.diag_client_missing,
        )
    }

    private fun runChecks() {
        val vpn = egress.vpnNetwork()
        val physical = egress.physicalNetwork()
        checks.text = activity.getString(R.string.relays_loading)
        activity.lifecycleScope.launch {
            val publicIp = egress.publicIp(vpn)
            checks.text = buildString {
                append("vpn transport: ")
                append(if (vpn != null) "up" else "down")
                append('\n')
                append("physical network: ")
                append(if (physical != null) "up" else "down")
                append('\n')
                append("egress through vpn: ")
                append(publicIp ?: "unreadable")
                append('\n')
                append("dns via tunnel: ")
                append(if (vpn != null) egress.dnsServers(vpn).joinToString(", ").ifEmpty { "none" } else "none")
            }
        }
    }

    private fun runLeakCheck() {
        leaks.text = activity.getString(R.string.relays_loading)
        activity.lifecycleScope.launch {
            val outside = egress.ipv6PublicIp(egress.physicalNetwork())
            leaks.text = if (outside != null) {
                "IPv6 leaves outside the tunnel: $outside"
            } else {
                "No IPv6 egress outside the tunnel."
            }
        }
    }

    /** Hands the client's own authorisation Intent to the system. */
    private fun requestAccess() {
        activity.lifecycleScope.launch {
            val intent = SessionController.client().permissionIntent()
            if (intent == null) {
                Toast.makeText(activity, R.string.diag_permission_granted, Toast.LENGTH_SHORT).show()
                return@launch
            }
            try {
                activity.startActivity(intent)
            } catch (error: Exception) {
                Toast.makeText(activity, error.message, Toast.LENGTH_LONG).show()
            }
        }
    }

    /** Makes the client raise Android's own VPN consent dialog. */
    private fun requestVpnPermission() {
        activity.lifecycleScope.launch {
            val intent = SessionController.client().vpnPermissionIntent()
            if (intent == null) {
                Toast.makeText(activity, R.string.diag_client_missing, Toast.LENGTH_LONG).show()
                return@launch
            }
            try {
                activity.startActivity(intent)
            } catch (error: Exception) {
                Toast.makeText(activity, error.message, Toast.LENGTH_LONG).show()
            }
        }
    }
}
