package net.vpngate.tv

import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.launch
import net.vpngate.tv.data.Prefs
import net.vpngate.tv.service.TunnelWatchdogService
import net.vpngate.tv.session.SessionController

/**
 * A TV has no tabs, no keyboard and no touch: one window, four pages, and a
 * left rail that both selects a page and holds the D-pad back out of it.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var nav: List<Button>
    private lateinit var pages: List<Page>
    private lateinit var railState: TextView
    private var current = -1

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        SessionController.init(this)

        railState = findViewById(R.id.rail_state)
        nav = listOf(
            findViewById(R.id.nav_overview),
            findViewById(R.id.nav_relays),
            findViewById(R.id.nav_settings),
            findViewById(R.id.nav_diagnostics),
        )
        pages = listOf(
            OverviewPage(this),
            RelaysPage(this),
            SettingsPage(this),
            DiagnosticsPage(this),
        )

        nav.forEachIndexed { index, button ->
            button.setOnClickListener { showPage(index) }
            // Focusing a rail entry is the TV "tab" gesture.
            button.setOnFocusChangeListener { _, focused -> if (focused) showPage(index) }
        }

        showPage(0)
        nav[0].requestFocus()

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                SessionController.state.collect { state ->
                    railState.text = Ui.stateTitle(this@MainActivity, state)
                    railState.setTextColor(Ui.tone(this@MainActivity, state))
                }
            }
        }

        autostart()
    }

    /** Also used by the Relays page after the viewer picks a relay. */
    fun showPage(index: Int) {
        if (index == current) return
        current = index
        pages.forEachIndexed { i, page ->
            if (i == index) {
                page.view.visibility = View.VISIBLE
                page.onShown()
            } else {
                page.onHidden()
                page.view.visibility = View.GONE
            }
        }
        nav.forEachIndexed { i, button -> button.isSelected = i == index }
        nav[index].nextFocusRightId = pages[index].primaryFocusId()
        pages[index].focusBackTo(nav[index].id)
    }

    /** "Connect when the app opens", honoured once per launch, not per rotation. */
    private fun autostart() {
        val settings = Prefs(this).settings()
        if (!settings.autoConnectOnLaunch || SessionController.isRunning()) return
        SessionController.connect(settings)
        if (settings.stayConnected) TunnelWatchdogService.start(this)
    }
}
