package net.vpngate.tv

import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.recyclerview.widget.RecyclerView
import java.util.Locale
import net.vpngate.tv.engine.Server

/** The feed as rows; a row is one focusable target, not a set of buttons. */
class RelayAdapter(
    private val onPick: (Server) -> Unit,
) : RecyclerView.Adapter<RelayAdapter.Holder>() {

    private val rows = ArrayList<Server>()

    fun submit(servers: List<Server>) {
        rows.clear()
        rows.addAll(servers)
        notifyDataSetChanged()
    }

    /** A probe landed: repaint just that row. */
    fun update(server: Server) {
        val index = rows.indexOfFirst { it.ip == server.ip }
        if (index < 0) return
        rows[index] = server
        notifyItemChanged(index)
    }

    override fun getItemCount(): Int = rows.size

    override fun onCreateViewHolder(parent: ViewGroup, viewType: Int): Holder {
        val row = LayoutInflater.from(parent.context).inflate(R.layout.item_relay, parent, false)
        return Holder(row)
    }

    override fun onBindViewHolder(holder: Holder, position: Int) = holder.bind(rows[position])

    inner class Holder(item: View) : RecyclerView.ViewHolder(item) {

        private val country: TextView = item.findViewById(R.id.relay_country)
        private val ip: TextView = item.findViewById(R.id.relay_ip)
        private val meta: TextView = item.findViewById(R.id.relay_meta)
        private val latency: TextView = item.findViewById(R.id.relay_latency)
        private val speed: TextView = item.findViewById(R.id.relay_speed)
        private val sessions: TextView = item.findViewById(R.id.relay_sessions)

        init {
            item.setOnClickListener {
                val position = bindingAdapterPosition
                if (position != RecyclerView.NO_POSITION) onPick(rows[position])
            }
        }

        fun bind(server: Server) {
            country.text = server.countryShort.ifBlank { "??" }
            ip.text = server.ip
            meta.text = buildString {
                append(if (server.isPortKnown) "port ${server.port}" else "port 443 assumed")
                append(" · ")
                append(Ui.speed(server.speedBps))
                append(" · score ")
                append(server.score)
            }
            latency.text = when {
                server.latencyMs != null -> Ui.latency(server.latencyMs)
                // Unmeasured: show the feed's hint, marked as such.
                server.pingMs != null -> String.format(Locale.US, "~%d ms", server.pingMs)
                else -> "—"
            }
            speed.text = String.format(Locale.US, "%.1f Mb/s", server.speedMbps)
            sessions.text = Ui.sessions(server.sessions)
        }
    }
}
