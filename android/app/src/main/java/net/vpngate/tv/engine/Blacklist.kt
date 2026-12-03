package net.vpngate.tv.engine

/**
 * Relays that failed us recently, with an expiry. Port of `state.Blacklist`:
 * the watchdog's memory survives a failover and a process restart.
 */
class Blacklist(
    private val ttlSeconds: Long = 900,
    private val clock: () -> Long = { System.currentTimeMillis() / 1000 },
    initial: Map<String, Long> = emptyMap(),
) {
    private val until = HashMap<String, Long>(initial)

    /** Called after every mutation so the caller can persist the snapshot. */
    var onChange: (() -> Unit)? = null

    operator fun contains(ip: String): Boolean {
        val expiry = until[ip] ?: return false
        if (expiry <= clock()) {
            until.remove(ip)
            onChange?.invoke()
            return false
        }
        return true
    }

    fun add(ip: String, ttl: Long = ttlSeconds) {
        until[ip] = clock() + ttl
        onChange?.invoke()
    }

    fun remove(ip: String) {
        if (until.remove(ip) != null) onChange?.invoke()
    }

    fun clear() {
        if (until.isEmpty()) return
        until.clear()
        onChange?.invoke()
    }

    /** Live entries only: expired relays are not "blocked", they simply aged out. */
    fun entries(): Map<String, Long> {
        val now = clock()
        until.entries.removeAll { it.value <= now }
        return HashMap(until)
    }
}
