package net.vpngate.tv

import android.app.Application
import net.vpngate.tv.session.SessionController

/**
 * The process is the app's whole lifetime: the watchdog service and the TV
 * window share one [SessionController], so it is initialised here rather than
 * by whichever component happens to start first.
 */
class VpnGateApp : Application() {
    override fun onCreate() {
        super.onCreate()
        SessionController.init(this)
    }
}
