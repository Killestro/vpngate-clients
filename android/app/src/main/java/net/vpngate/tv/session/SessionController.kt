package net.vpngate.tv.session

import android.content.Context
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import net.vpngate.tv.data.FeedRepository
import net.vpngate.tv.data.Prefs
import net.vpngate.tv.engine.Blacklist
import net.vpngate.tv.engine.Ovpn
import net.vpngate.tv.engine.Prober
import net.vpngate.tv.engine.Selector
import net.vpngate.tv.engine.Server
import net.vpngate.tv.engine.SessionState
import net.vpngate.tv.engine.Settings
import net.vpngate.tv.engine.Supervisor
import net.vpngate.tv.net.Egress
import net.vpngate.tv.tunnel.OpenVpnForAndroidBackend

/**
 * The one session in this process: it owns the supervisor, the backend and the
 * state both the TV window and the watchdog notification observe.
 *
 * Process-scoped on purpose. Android keeps the process alive while the
 * foreground watchdog service runs, and if it is killed anyway the tunnel
 * itself keeps running inside the OpenVPN client — this app only loses its
 * watchdog until the service restarts.
 */
object SessionController {

    /** Relays probed per sweep: TV CPUs and a living-room network both prefer fewer. */
    private const val SHORTLIST = 12
    private const val LOG_LINES = 200

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    @Volatile
    private var appContext: Context? = null

    private var supervisor: Supervisor? = null
    private var job: Job? = null
    private var backend: OpenVpnForAndroidBackend? = null

    private val _state = MutableStateFlow<SessionState>(SessionState.Idle)
    val state: StateFlow<SessionState> = _state.asStateFlow()

    private val _log = MutableStateFlow<List<String>>(emptyList())
    val log: StateFlow<List<String>> = _log.asStateFlow()

    private val _discovery = MutableStateFlow<FeedRepository.Discovery?>(null)
    val discovery: StateFlow<FeedRepository.Discovery?> = _discovery.asStateFlow()

    fun init(context: Context) {
        if (appContext == null) appContext = context.applicationContext
    }

    private fun context(): Context = appContext ?: error("SessionController.init() was never called")

    fun prefs(): Prefs = Prefs(context())

    fun repository(): FeedRepository = FeedRepository(context(), prefs())

    fun isRunning(): Boolean = job?.isActive == true

    fun client(): OpenVpnForAndroidBackend = backend ?: OpenVpnForAndroidBackend(context()).also { backend = it }

    fun connect(settings: Settings = prefs().settings()): Unit = start(settings, null)

    /**
     * Connect to one relay the viewer picked on the Relays page, skipping the
     * selection sweep. Once that relay fails, the sweep takes over again.
     */
    fun connectTo(server: Server): Unit = start(prefs().settings(), server)

    private fun start(settings: Settings, manual: Server?) {
        if (isRunning()) return
        val client = client()
        if (!client.installed()) {
            setState(SessionState.Stopped("OpenVPN for Android is not installed on this TV"))
            return
        }

        val prefs = prefs()
        val blacklist = Blacklist(settings.blacklistTtlSeconds, initial = prefs.blacklist()).apply {
            onChange = { prefs.saveBlacklist(entries()) }
        }
        val verifier = AndroidVerifier(Egress(context()), settings.warnOnIpv6Leak)
        val prober = Prober(settings.probeTimeoutMs, settings.probeAttempts, settings.probeWorkers)
        val repository = FeedRepository(context(), prefs)

        val supervisor = Supervisor(
            settings = settings,
            backend = client,
            verifier = verifier,
            blacklist = blacklist,
            candidates = { refresh ->
                if (manual != null && !refresh) {
                    appendLog("selection: ${manual.label} picked by the user")
                    listOf(manual)
                } else {
                    candidates(repository, prober, settings, blacklist, refresh)
                }
            },
            configFor = { server -> Ovpn.prepare(server) },
            log = ::appendLog,
        )
        this.supervisor = supervisor

        job = scope.launch {
            val collector = launch { supervisor.state.collect { _state.value = it } }
            try {
                supervisor.run()
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                appendLog("supervisor stopped: ${error.message}")
                _state.value = SessionState.Stopped(error.message ?: "supervisor stopped")
            } finally {
                collector.cancel()
            }
        }
    }

    /** Disconnect: tear the tunnel down and stop watching. */
    fun disconnect() {
        val running = supervisor
        if (running == null || !isRunning()) {
            job?.cancel()
            scope.launch {
                client().disconnect()
                setState(SessionState.Stopped("disconnected by the user"))
            }
            return
        }
        scope.launch {
            running.disconnect()
            job?.cancel()
            setState(SessionState.Stopped("disconnected by the user"))
        }
    }

    /** Stop watching but leave a working tunnel up (the desktop's "Quit"). */
    fun stopWatching() {
        supervisor?.requestStop()
    }

    fun clearBlacklist() {
        prefs().saveBlacklist(emptyMap())
        appendLog("blacklist cleared")
    }

    fun clearLog() {
        _log.value = emptyList()
    }

    fun refreshDiscovery(refresh: Boolean = false) {
        scope.launch {
            try {
                val discovery = repository().discover(refresh, prefs().settings())
                _discovery.value = discovery
                for (warning in discovery.warnings) appendLog("feed: $warning")
            } catch (error: Exception) {
                appendLog("feed: ${error.message}")
            }
        }
    }

    suspend fun loadDiscovery(refresh: Boolean, settings: Settings): FeedRepository.Discovery {
        val discovery = repository().discover(refresh, settings)
        _discovery.value = discovery
        return discovery
    }

    private suspend fun candidates(
        repository: FeedRepository,
        prober: Prober,
        settings: Settings,
        blacklist: Blacklist,
        refresh: Boolean,
    ): List<Server> {
        val discovery = repository.discover(refresh, settings)
        _discovery.value = discovery
        appendLog(
            "feed: ${discovery.servers.size} relays (${discovery.source}), ${discovery.ported} with a port",
        )
        val filtered = Selector.filter(
            servers = discovery.servers,
            countries = settings.preferredCountries,
            exclude = settings.excludeCountries,
            minSpeedMbps = settings.minSpeedMbps,
            maxSessions = settings.maxSessions.takeIf { it > 0 },
            blacklist = { ip -> blacklist.contains(ip) },
        )
        if (filtered.isEmpty()) {
            appendLog("selection: every relay was filtered out; loosen the settings")
            return emptyList()
        }
        val shortlist = Selector.sortBy(filtered, "score").take(SHORTLIST)
        appendLog("selection: probing ${shortlist.size} of ${filtered.size} candidate(s)")
        val probed = prober.probeAll(shortlist)
        val reachable = probed.count { it.latencyMs != null }
        appendLog("selection: $reachable reachable")
        return Selector.rank(probed)
    }

    private fun setState(state: SessionState) {
        _state.value = state
    }

    private fun appendLog(line: String) {
        val stamp = java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.US).format(java.util.Date())
        _log.value = (_log.value + "$stamp  $line").takeLast(LOG_LINES)
    }
}
