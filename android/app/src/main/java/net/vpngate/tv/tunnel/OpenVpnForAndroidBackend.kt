package net.vpngate.tv.tunnel

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.os.IBinder
import de.blinkt.openvpn.api.IOpenVPNAPIService
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull
import net.vpngate.tv.engine.Server
import net.vpngate.tv.engine.TunnelBackend
import net.vpngate.tv.engine.TunnelException

/**
 * `TunnelBackend` over the external API of **OpenVPN for Android** — the
 * Android counterpart of the desktop client's SoftEther driver.
 *
 * Android has no system OpenVPN engine and shipping one would mean a GPL
 * native core, so the tunnel is delegated to the client the user installed and
 * this app drives it: `startVPN(inlineConfig)` for an automatic, per-relay
 * connect (which is what makes failover possible at all) and `disconnect()`.
 *
 * The client's own status is never trusted for "connected" — that verdict comes
 * from [net.vpngate.tv.session.AndroidVerifier], which reads the OS.
 */
class OpenVpnForAndroidBackend(context: Context) : TunnelBackend {

    override val label: String = CLIENT_LABEL

    private val app: Context = context.applicationContext

    @Volatile
    private var api: IOpenVPNAPIService? = null

    @Volatile
    private var pending: CompletableDeferred<IOpenVPNAPIService>? = null

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            val service = binder?.let { IOpenVPNAPIService.Stub.asInterface(it) }
            api = service
            val waiting = pending
            pending = null
            if (service == null) {
                waiting?.completeExceptionally(TunnelException("$CLIENT_LABEL answered with an empty API binder"))
            } else {
                waiting?.complete(service)
            }
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            api = null
        }
    }

    /** Is an OpenVPN client with the external API installed on this TV? */
    fun installed(): Boolean = try {
        app.packageManager.queryIntentServices(Intent(API_ACTION).setPackage(PACKAGE), 0).isNotEmpty()
    } catch (error: Exception) {
        false
    }

    private suspend fun service(): IOpenVPNAPIService {
        api?.let { return it }
        val waiting = CompletableDeferred<IOpenVPNAPIService>()
        pending = waiting
        val bound = try {
            app.bindService(Intent(API_ACTION).setPackage(PACKAGE), connection, Context.BIND_AUTO_CREATE)
        } catch (error: Exception) {
            false
        }
        if (!bound) {
            pending = null
            throw TunnelException("$CLIENT_LABEL is not installed on this TV")
        }
        return withTimeoutOrNull(BIND_TIMEOUT_MS) { waiting.await() }
            ?: throw TunnelException("$CLIENT_LABEL did not answer its API binding")
    }

    /**
     * The Intent the user has to accept before this app may drive the client.
     * Null when permission was already granted.
     */
    suspend fun permissionIntent(): Intent? = try {
        service().prepare(app.packageName)
    } catch (error: Exception) {
        null
    }

    /** An Intent that makes the *client* raise Android's own VPN permission dialog. */
    suspend fun vpnPermissionIntent(): Intent? = try {
        service().prepareVPNService()
    } catch (error: Exception) {
        null
    }

    override suspend fun connect(server: Server, config: String) {
        val service = try {
            service()
        } catch (error: Exception) {
            throw TunnelException(error.message ?: "could not reach $CLIENT_LABEL", error)
        }
        val permission = try {
            service.prepare(app.packageName)
        } catch (error: Exception) {
            throw TunnelException("could not ask $CLIENT_LABEL for access: ${error.message}", error)
        }
        if (permission != null) {
            throw TunnelException(
                "$CLIENT_LABEL has not authorised VPnGate yet. Open Diagnostics and grant access, then connect again.",
            )
        }
        try {
            service.startVPN(config)
        } catch (error: Exception) {
            throw TunnelException("$CLIENT_LABEL refused the profile: ${error.message}", error)
        }
    }

    override suspend fun disconnect() {
        val service = api ?: return
        try {
            service.disconnect()
        } catch (error: Exception) {
            // Teardown is idempotent: a dead client is already "disconnected".
        }
    }

    private companion object {
        const val PACKAGE = "de.blinkt.openvpn"
        const val API_ACTION = "de.blinkt.openvpn.api.IOpenVPNAPIService"
        const val CLIENT_LABEL = "OpenVPN for Android"
        const val BIND_TIMEOUT_MS = 5_000L
    }
}
