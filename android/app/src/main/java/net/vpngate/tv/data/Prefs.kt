package net.vpngate.tv.data

import android.content.Context
import net.vpngate.tv.engine.Settings

/**
 * Settings, the blacklist snapshot and the feed cache age, in one place.
 *
 * SharedPreferences rather than a JSON file: a TV may lose power at any moment
 * and `apply()` is atomic per key, where a hand-written file rewrite is a torn
 * write waiting to happen.
 */
class Prefs(context: Context) {

    private val sp = context.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    fun settings(): Settings {
        val defaults = Settings.DEFAULT
        return Settings(
            preferredCountries = csv(KEY_COUNTRIES),
            excludeCountries = csv(KEY_EXCLUDE),
            minSpeedMbps = sp.getFloat(KEY_MIN_SPEED, defaults.minSpeedMbps.toFloat()).toDouble(),
            maxSessions = sp.getInt(KEY_MAX_SESSIONS, defaults.maxSessions),
            watchdogIntervalSeconds = sp.getInt(KEY_INTERVAL, defaults.watchdogIntervalSeconds),
            watchdogFailures = sp.getInt(KEY_FAILURES, defaults.watchdogFailures),
            blacklistTtlSeconds = sp.getLong(KEY_BLACKLIST_TTL, defaults.blacklistTtlSeconds),
            feedTtlSeconds = sp.getLong(KEY_FEED_TTL, defaults.feedTtlSeconds),
            stayConnected = sp.getBoolean(KEY_STAY, defaults.stayConnected),
            startOnBoot = sp.getBoolean(KEY_BOOT, defaults.startOnBoot),
            autoConnectOnLaunch = sp.getBoolean(KEY_AUTOCONNECT, defaults.autoConnectOnLaunch),
            warnOnIpv6Leak = sp.getBoolean(KEY_IPV6, defaults.warnOnIpv6Leak),
        )
    }

    fun save(settings: Settings) {
        sp.edit()
            .putString(KEY_COUNTRIES, settings.preferredCountries.joinToString(","))
            .putString(KEY_EXCLUDE, settings.excludeCountries.joinToString(","))
            .putFloat(KEY_MIN_SPEED, settings.minSpeedMbps.toFloat())
            .putInt(KEY_MAX_SESSIONS, settings.maxSessions)
            .putInt(KEY_INTERVAL, settings.watchdogIntervalSeconds)
            .putInt(KEY_FAILURES, settings.watchdogFailures)
            .putLong(KEY_BLACKLIST_TTL, settings.blacklistTtlSeconds)
            .putLong(KEY_FEED_TTL, settings.feedTtlSeconds)
            .putBoolean(KEY_STAY, settings.stayConnected)
            .putBoolean(KEY_BOOT, settings.startOnBoot)
            .putBoolean(KEY_AUTOCONNECT, settings.autoConnectOnLaunch)
            .putBoolean(KEY_IPV6, settings.warnOnIpv6Leak)
            .apply()
    }

    /** ip -> expiry (epoch seconds), as restored into the engine blacklist. */
    fun blacklist(): Map<String, Long> {
        val raw = sp.getString(KEY_BLACKLIST, "").orEmpty()
        if (raw.isBlank()) return emptyMap()
        val entries = HashMap<String, Long>()
        for (row in raw.split(';')) {
            val parts = row.split('=')
            if (parts.size != 2) continue
            val ip = parts[0].trim()
            val expiry = parts[1].trim().toLongOrNull() ?: continue
            if (ip.isNotEmpty()) entries[ip] = expiry
        }
        return entries
    }

    fun saveBlacklist(entries: Map<String, Long>) {
        val raw = entries.entries.joinToString(";") { "${it.key}=${it.value}" }
        sp.edit().putString(KEY_BLACKLIST, raw).apply()
    }

    var feedFetchedAt: Long
        get() = sp.getLong(KEY_FEED_AT, 0L)
        set(value) {
            sp.edit().putLong(KEY_FEED_AT, value).apply()
        }

    private fun csv(key: String): List<String> =
        sp.getString(key, "").orEmpty().split(',').map { it.trim() }.filter { it.isNotEmpty() }

    private companion object {
        const val FILE = "vpngate-tv"
        const val KEY_COUNTRIES = "countries"
        const val KEY_EXCLUDE = "exclude"
        const val KEY_MIN_SPEED = "min_speed"
        const val KEY_MAX_SESSIONS = "max_sessions"
        const val KEY_INTERVAL = "watchdog_interval"
        const val KEY_FAILURES = "watchdog_failures"
        const val KEY_BLACKLIST_TTL = "blacklist_ttl"
        const val KEY_FEED_TTL = "feed_ttl"
        const val KEY_STAY = "stay_connected"
        const val KEY_BOOT = "start_on_boot"
        const val KEY_AUTOCONNECT = "auto_connect"
        const val KEY_IPV6 = "warn_ipv6"
        const val KEY_BLACKLIST = "blacklist"
        const val KEY_FEED_AT = "feed_fetched_at"
    }
}
