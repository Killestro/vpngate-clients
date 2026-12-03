package net.vpngate.tv.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import net.vpngate.tv.data.Prefs
import net.vpngate.tv.session.SessionController

/**
 * "Start on boot": a TV is the one device where nobody opens the VPN app after
 * a power cut, so the option is off by default but honoured here.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val settings = Prefs(context).settings()
        if (!settings.startOnBoot) return
        SessionController.init(context)
        TunnelWatchdogService.start(context)
    }
}
