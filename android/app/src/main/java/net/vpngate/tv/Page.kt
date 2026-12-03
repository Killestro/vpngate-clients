package net.vpngate.tv

import android.view.View

/** One of the four pages in the single window. */
interface Page {

    val view: View

    /** Where a D-pad right from the rail should land. */
    fun primaryFocusId(): Int

    fun onShown() {}

    fun onHidden() {}

    /**
     * D-pad left from the page's first control returns to its rail entry, so a
     * remote never gets stuck inside a page.
     */
    fun focusBackTo(navId: Int) {
        val first = view.findViewById<View>(primaryFocusId())
        if (first != null) first.nextFocusLeftId = navId
    }
}
