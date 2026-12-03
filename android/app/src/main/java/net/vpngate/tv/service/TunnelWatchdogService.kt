package net.vpngate.tv.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import net.vpngate.tv.MainActivity
import net.vpngate.tv.R
import net.vpngate.tv.data.Prefs
import net.vpngate.tv.engine.SessionState
import net.vpngate.tv.session.SessionController

/**
 * Keeps the watchdog alive while the TV shows something else.
 *
 * The tunnel is owned by the OpenVPN client, so this service only supervises:
 * it holds the process up, mirrors the session into an ongoing notification and
 * stops itself once there is nothing left to watch.
 */
class TunnelWatchdogService : LifecycleService() {

    private var sawRunning = false

    override fun onCreate() {
        super.onCreate()
        SessionController.init(this)
        createChannel()
        startForeground(NOTIFICATION_ID, notification(SessionController.state.value))

        lifecycleScope.launch {
            SessionController.state.collect { state ->
                val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                manager.notify(NOTIFICATION_ID, notification(state))
                when (state) {
                    is SessionState.Connecting, is SessionState.Connected, is SessionState.Retrying -> sawRunning = true
                    is SessionState.Stopped -> if (sawRunning) stopSelf()
                    SessionState.Idle -> Unit
                }
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        when (intent?.action) {
            ACTION_DISCONNECT -> {
                SessionController.disconnect()
                stopSelf()
            }
            ACTION_STOP_WATCHING -> {
                SessionController.stopWatching()
                stopSelf()
            }
            else -> if (!SessionController.isRunning()) {
                SessionController.connect(SessionController.prefs().settings())
            }
        }
        return START_STICKY
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (manager.getNotificationChannel(CHANNEL) != null) return
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL, getString(R.string.notification_channel), NotificationManager.IMPORTANCE_LOW).apply {
                description = getString(R.string.notification_channel_hint)
                setShowBadge(false)
            },
        )
    }

    private fun notification(state: SessionState): Notification {
        val (title, body) = describe(state)
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val disconnect = PendingIntent.getService(
            this,
            1,
            Intent(this, TunnelWatchdogService::class.java).setAction(ACTION_DISCONNECT),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setContentIntent(open)
            .addAction(R.drawable.ic_notification, getString(R.string.action_disconnect), disconnect)
            .build()
    }

    private fun describe(state: SessionState): Pair<String, String> = when (state) {
        is SessionState.Connected ->
            getString(R.string.notification_connected, state.server.country, state.server.endpoint) to
                state.verification.detail
        is SessionState.Connecting ->
            getString(R.string.notification_connecting) to
                getString(R.string.notification_connecting_body, state.server.endpoint, state.attempt)
        is SessionState.Retrying ->
            getString(R.string.notification_retrying) to state.reason
        is SessionState.Stopped -> getString(R.string.app_name) to state.reason
        SessionState.Idle -> getString(R.string.app_name) to getString(R.string.state_idle)
    }

    companion object {
        private const val CHANNEL = "vpngate-session"
        private const val NOTIFICATION_ID = 41
        const val ACTION_DISCONNECT = "net.vpngate.tv.DISCONNECT"
        const val ACTION_STOP_WATCHING = "net.vpngate.tv.STOP_WATCHING"

        fun start(context: Context) {
            ContextCompat.startForegroundService(
                context,
                Intent(context, TunnelWatchdogService::class.java),
            )
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, TunnelWatchdogService::class.java))
        }

        fun startIfStayingConnected(context: Context) {
            if (Prefs(context).settings().stayConnected) start(context)
        }
    }
}
