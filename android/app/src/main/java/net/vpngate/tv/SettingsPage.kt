package net.vpngate.tv

import android.view.View
import android.widget.Button
import android.widget.Switch
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import net.vpngate.tv.data.Prefs
import net.vpngate.tv.engine.Selector
import net.vpngate.tv.engine.Server
import net.vpngate.tv.engine.Settings
import net.vpngate.tv.service.TunnelWatchdogService
import net.vpngate.tv.session.SessionController

/**
 * Settings with no text fields: every knob is either a switch or a button that
 * cycles through a short, explainable list. Typing on a TV remote is the one
 * interaction this app refuses to require.
 */
class SettingsPage(private val activity: MainActivity) : Page {

    override val view: View = activity.findViewById(R.id.page_settings)

    private val prefs = Prefs(activity)
    private var settings: Settings = prefs.settings()

    /** True while views are being filled from [settings], so listeners stay quiet. */
    private var rendering = false

    private val country: Button = view.findViewById(R.id.pick_country)
    private val speed: Button = view.findViewById(R.id.pick_speed)
    private val sessions: Button = view.findViewById(R.id.pick_sessions)
    private val interval: Button = view.findViewById(R.id.pick_interval)
    private val failures: Button = view.findViewById(R.id.pick_failures)
    private val stay: Switch = view.findViewById(R.id.toggle_stay)
    private val autoconnect: Switch = view.findViewById(R.id.toggle_autoconnect)
    private val boot: Switch = view.findViewById(R.id.toggle_boot)
    private val ipv6: Switch = view.findViewById(R.id.toggle_ipv6)

    init {
        country.setOnClickListener { pickCountry() }

        speed.setOnClickListener {
            val options = listOf(0.0, 1.0, 3.0, 5.0, 10.0, 20.0)
            save(settings.copy(minSpeedMbps = next(options, settings.minSpeedMbps)))
        }
        sessions.setOnClickListener {
            save(settings.copy(maxSessions = next(listOf(0, 50, 200, 1000), settings.maxSessions)))
        }
        interval.setOnClickListener {
            save(settings.copy(watchdogIntervalSeconds = next(listOf(5, 10, 20, 30, 60), settings.watchdogIntervalSeconds)))
        }
        failures.setOnClickListener {
            save(settings.copy(watchdogFailures = next(listOf(1, 2, 3, 5), settings.watchdogFailures)))
        }

        stay.setOnCheckedChangeListener { _, checked ->
            if (rendering) return@setOnCheckedChangeListener
            save(settings.copy(stayConnected = checked))
            if (checked) TunnelWatchdogService.startIfStayingConnected(activity) else TunnelWatchdogService.stop(activity)
        }
        autoconnect.setOnCheckedChangeListener { _, checked ->
            if (rendering) return@setOnCheckedChangeListener
            save(settings.copy(autoConnectOnLaunch = checked))
        }
        boot.setOnCheckedChangeListener { _, checked ->
            if (rendering) return@setOnCheckedChangeListener
            save(settings.copy(startOnBoot = checked))
        }
        ipv6.setOnCheckedChangeListener { _, checked ->
            if (rendering) return@setOnCheckedChangeListener
            save(settings.copy(warnOnIpv6Leak = checked))
        }

        view.findViewById<Button>(R.id.clear_blacklist).setOnClickListener {
            SessionController.clearBlacklist()
            Toast.makeText(activity, R.string.blacklist_cleared, Toast.LENGTH_SHORT).show()
        }
    }

    override fun primaryFocusId(): Int = R.id.pick_country

    override fun onShown() {
        settings = prefs.settings()
        render()
    }

    private fun save(updated: Settings) {
        settings = updated
        prefs.save(updated)
        render()
    }

    private fun render() {
        rendering = true
        country.text = settings.preferredCountries.firstOrNull()
            ?: activity.getString(R.string.value_any_country)
        speed.text = if (settings.minSpeedMbps <= 0.0) {
            activity.getString(R.string.value_any_speed)
        } else {
            activity.getString(R.string.value_mbps, settings.minSpeedMbps.toInt())
        }
        sessions.text = if (settings.maxSessions <= 0) {
            activity.getString(R.string.value_no_limit)
        } else {
            settings.maxSessions.toString()
        }
        interval.text = activity.getString(R.string.value_seconds, settings.watchdogIntervalSeconds)
        failures.text = settings.watchdogFailures.toString()
        stay.isChecked = settings.stayConnected
        autoconnect.isChecked = settings.autoConnectOnLaunch
        boot.isChecked = settings.startOnBoot
        ipv6.isChecked = settings.warnOnIpv6Leak
        rendering = false
    }

    /** The country list comes from today's feed, so it only offers real relays. */
    private fun pickCountry() {
        val known = SessionController.discovery.value
        if (known != null) {
            chooseCountry(known.servers)
            return
        }
        activity.lifecycleScope.launch {
            val servers = try {
                SessionController.loadDiscovery(false, prefs.settings()).servers
            } catch (error: Exception) {
                emptyList<Server>()
            }
            chooseCountry(servers)
        }
    }

    private fun chooseCountry(servers: List<Server>) {
        if (servers.isEmpty()) {
            Toast.makeText(activity, R.string.relays_empty, Toast.LENGTH_SHORT).show()
            return
        }
        val countries = Selector.countries(servers)
        val labels = ArrayList<String>(countries.size + 1)
        labels += activity.getString(R.string.value_any_country)
        countries.forEach { labels += "${it.short} — ${it.long} (${it.count})" }

        AlertDialog.Builder(activity)
            .setTitle(R.string.label_country)
            .setItems(labels.toTypedArray()) { _, index ->
                val chosen = if (index == 0) emptyList() else listOf(countries[index - 1].short)
                save(settings.copy(preferredCountries = chosen))
            }
            .show()
    }

    private fun <T> next(options: List<T>, current: T): T {
        val index = options.indexOf(current)
        return options[if (index < 0) 0 else (index + 1) % options.size]
    }
}
