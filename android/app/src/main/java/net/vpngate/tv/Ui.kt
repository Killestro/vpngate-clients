package net.vpngate.tv

import android.content.Context
import androidx.core.content.ContextCompat
import java.util.Locale
import net.vpngate.tv.engine.SessionState

/**
 * Formatting shared by the pages, so a state reads the same in the rail, the
 * Overview hero and the notification.
 */
object Ui {

    fun toneId(state: SessionState): Int = when (state) {
        is SessionState.Connected -> R.color.green
        is SessionState.Connecting, is SessionState.Retrying -> R.color.amber
        is SessionState.Stopped -> R.color.red
        SessionState.Idle -> R.color.dim
    }

    fun tone(context: Context, state: SessionState): Int = ContextCompat.getColor(context, toneId(state))

    fun stateTitle(context: Context, state: SessionState): String = when (state) {
        is SessionState.Connected -> context.getString(R.string.state_connected)
        is SessionState.Connecting -> context.getString(R.string.state_connecting)
        is SessionState.Retrying -> context.getString(R.string.state_retrying)
        is SessionState.Stopped -> context.getString(R.string.state_stopped)
        SessionState.Idle -> context.getString(R.string.state_idle)
    }

    /** Second line: which relay, or why there is none. */
    fun stateHeadline(context: Context, state: SessionState): String = when (state) {
        is SessionState.Connected -> "${state.server.country} · ${state.server.endpoint}"
        is SessionState.Connecting -> "${state.server.endpoint} · attempt ${state.attempt}"
        is SessionState.Retrying -> "${state.server.endpoint} · ${state.reason}"
        is SessionState.Stopped -> state.reason
        SessionState.Idle -> context.getString(R.string.app_subtitle)
    }

    /** Third line: the OS verdict the state machine acted on. */
    fun stateMeta(state: SessionState): String = when (state) {
        is SessionState.Connected -> state.verification.detail
        is SessionState.Retrying -> state.reason
        is SessionState.Connecting -> ""
        is SessionState.Stopped -> ""
        SessionState.Idle -> ""
    }

    fun uptime(millis: Long): String {
        val seconds = (millis / 1000).coerceAtLeast(0)
        val hours = seconds / 3600
        val minutes = (seconds % 3600) / 60
        val rest = seconds % 60
        return if (hours > 0) {
            String.format(Locale.US, "%d:%02d:%02d", hours, minutes, rest)
        } else {
            String.format(Locale.US, "%02d:%02d", minutes, rest)
        }
    }

    /** Measured latency; an em dash when the probe never completed. */
    fun latency(ms: Double?): String = if (ms == null) "—" else String.format(Locale.US, "%.0f ms", ms)

    fun speed(bps: Long): String = String.format(Locale.US, "%.1f Mb/s", bps / 1_000_000.0)

    fun sessions(count: Int): String = String.format(Locale.US, "%d sessions", count)
}
