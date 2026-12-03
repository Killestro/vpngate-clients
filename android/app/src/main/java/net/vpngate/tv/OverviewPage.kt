package net.vpngate.tv

import android.view.View
import android.widget.Button
import android.widget.TextView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import net.vpngate.tv.engine.SessionState
import net.vpngate.tv.service.TunnelWatchdogService
import net.vpngate.tv.session.SessionController

/**
 * Where the tunnel's state is shown: the hero line, the big power button, four
 * numbers and the tail of the log. Everything here comes from the supervisor's
 * own state, which in turn comes from the OS.
 */
class OverviewPage(private val activity: MainActivity) : Page {

    override val view: View = activity.findViewById(R.id.page_overview)

    private val title: TextView = view.findViewById(R.id.state_title)
    private val detail: TextView = view.findViewById(R.id.state_detail)
    private val meta: TextView = view.findViewById(R.id.state_meta)
    private val power: Button = view.findViewById(R.id.power_button)
    private val hint: TextView = view.findViewById(R.id.power_hint)
    private val relay: TextView = view.findViewById(R.id.fact_relay)
    private val egress: TextView = view.findViewById(R.id.fact_egress)
    private val latency: TextView = view.findViewById(R.id.fact_latency)
    private val uptime: TextView = view.findViewById(R.id.fact_uptime)
    private val banner: TextView = view.findViewById(R.id.ipv6_banner)
    private val logView: TextView = view.findViewById(R.id.overview_log)

    private val none = activity.getString(R.string.value_none)

    init {
        power.setOnClickListener { toggle() }

        activity.lifecycleScope.launch {
            activity.repeatOnLifecycle(Lifecycle.State.STARTED) {
                launch { SessionController.state.collect { render(it) } }
                launch {
                    SessionController.log.collect { lines ->
                        logView.text = lines.takeLast(7).joinToString("\n")
                    }
                }
                launch {
                    // The uptime badge only needs a once-a-second nudge.
                    while (true) {
                        tick()
                        delay(1_000)
                    }
                }
            }
        }
    }

    override fun primaryFocusId(): Int = R.id.power_button

    private fun toggle() {
        if (SessionController.isRunning()) {
            SessionController.disconnect()
            TunnelWatchdogService.stop(activity)
            return
        }
        val settings = SessionController.prefs().settings()
        SessionController.connect(settings)
        if (settings.stayConnected) TunnelWatchdogService.start(activity)
    }

    private fun tick() {
        val state = SessionController.state.value
        if (state is SessionState.Connected) {
            uptime.text = Ui.uptime(System.currentTimeMillis() - state.sinceMillis)
        }
    }

    private fun render(state: SessionState) {
        title.text = Ui.stateTitle(activity, state)
        title.setTextColor(Ui.tone(activity, state))
        detail.text = Ui.stateHeadline(activity, state)
        meta.text = Ui.stateMeta(state)

        when (state) {
            is SessionState.Connected -> {
                power.text = activity.getString(R.string.action_disconnect)
                hint.text = activity.getString(R.string.power_hint_watching)
                relay.text = state.server.countryShort.ifBlank { state.server.ip }
                relay.contentDescription = state.server.endpoint
                egress.text = state.verification.egressIp ?: none
                latency.text = Ui.latency(state.server.latencyMs)
                uptime.text = Ui.uptime(System.currentTimeMillis() - state.sinceMillis)
            }
            is SessionState.Connecting -> {
                power.text = activity.getString(R.string.action_cancel)
                hint.text = ""
                relay.text = state.server.countryShort.ifBlank { state.server.ip }
                relay.contentDescription = state.server.endpoint
                egress.text = none
                latency.text = Ui.latency(state.server.latencyMs)
                uptime.text = none
            }
            is SessionState.Retrying -> {
                power.text = activity.getString(R.string.action_cancel)
                hint.text = ""
                relay.text = state.server.countryShort.ifBlank { state.server.ip }
                relay.contentDescription = state.server.endpoint
                egress.text = none
                latency.text = Ui.latency(state.server.latencyMs)
                uptime.text = none
            }
            is SessionState.Stopped, SessionState.Idle -> {
                power.text = activity.getString(R.string.action_connect)
                hint.text = ""
                relay.text = none
                relay.contentDescription = null
                egress.text = none
                latency.text = none
                uptime.text = none
            }
        }

        val leaking = (state as? SessionState.Connected)?.verification?.ipv6Leak == true
        banner.visibility = if (leaking) View.VISIBLE else View.GONE
    }
}
