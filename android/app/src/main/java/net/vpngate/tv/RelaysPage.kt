package net.vpngate.tv

import android.view.View
import android.widget.Button
import android.widget.TextView
import androidx.lifecycle.lifecycleScope
import androidx.recyclerview.widget.LinearLayoutManager
import androidx.recyclerview.widget.RecyclerView
import kotlinx.coroutines.launch
import net.vpngate.tv.engine.Prober
import net.vpngate.tv.engine.Selector
import net.vpngate.tv.engine.Server
import net.vpngate.tv.service.TunnelWatchdogService
import net.vpngate.tv.session.SessionController

/**
 * The feed as a browsable list, with two actions a remote can reach: measure
 * the shortlist's latency, or connect straight to the relay under the cursor.
 */
class RelaysPage(private val activity: MainActivity) : Page {

    override val view: View = activity.findViewById(R.id.page_relays)

    private val note: TextView = view.findViewById(R.id.relay_note)
    private val list: RecyclerView = view.findViewById(R.id.relay_list)
    private val adapter = RelayAdapter { server -> connect(server) }

    private var servers: List<Server> = emptyList()
    private var loading = false
    private var probing = false

    init {
        list.layoutManager = LinearLayoutManager(activity)
        list.adapter = adapter
        view.findViewById<Button>(R.id.relay_refresh).setOnClickListener { load(refresh = true) }
        view.findViewById<Button>(R.id.relay_probe).setOnClickListener { probe() }
    }

    override fun primaryFocusId(): Int = R.id.relay_probe

    override fun onShown() {
        if (servers.isEmpty() && !loading) load(refresh = false)
    }

    private fun load(refresh: Boolean) {
        if (loading) return
        loading = true
        note.text = activity.getString(R.string.relays_loading)
        activity.lifecycleScope.launch {
            try {
                val settings = SessionController.prefs().settings()
                val discovery = SessionController.loadDiscovery(refresh, settings)
                servers = Selector.sortBy(Selector.filter(discovery.servers), "score")
                adapter.submit(servers)
                note.text = if (servers.isEmpty()) {
                    activity.getString(R.string.relays_empty)
                } else {
                    activity.getString(R.string.relays_count, servers.size, discovery.ported, discovery.source)
                }
            } catch (error: Exception) {
                note.text = error.message ?: activity.getString(R.string.relays_empty)
            } finally {
                loading = false
            }
        }
    }

    /**
     * Probing the whole feed would hammer a few thousand IPs from a TV, so only
     * the best 60 by the feed's own score are measured — that is the part of the
     * list a viewer would actually consider.
     */
    private fun probe() {
        if (probing) return
        val targets = Selector.sortBy(servers, "score").take(PROBE_LIMIT)
        if (targets.isEmpty()) {
            note.text = activity.getString(R.string.relays_empty)
            return
        }
        probing = true
        var done = 0
        activity.lifecycleScope.launch {
            val settings = SessionController.prefs().settings()
            val prober = Prober(settings.probeTimeoutMs, settings.probeAttempts, settings.probeWorkers)
            try {
                val measured = prober.probeAll(targets) { server ->
                    activity.runOnUiThread {
                        done++
                        adapter.update(server)
                        note.text = activity.getString(R.string.probe_progress, done, targets.size)
                    }
                }
                val byIp = measured.associateBy { it.ip }
                servers = servers.map { byIp[it.ip] ?: it }
                adapter.submit(Selector.rank(servers))
                note.text = activity.getString(R.string.probe_done)
            } catch (error: Exception) {
                note.text = error.message ?: activity.getString(R.string.probe_done)
            } finally {
                probing = false
            }
        }
    }

    private fun connect(server: Server) {
        val settings = SessionController.prefs().settings()
        SessionController.connectTo(server)
        if (settings.stayConnected) TunnelWatchdogService.start(activity)
        activity.showPage(0)
    }

    private companion object {
        const val PROBE_LIMIT = 60
    }
}
