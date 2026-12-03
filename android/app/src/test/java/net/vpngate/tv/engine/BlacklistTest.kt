package net.vpngate.tv.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BlacklistTest {

    @Test
    fun `entries expire on the ttl`() {
        var now = 1_000L
        val blacklist = Blacklist(ttlSeconds = 60, clock = { now })
        blacklist.add("1.1.1.1")
        assertTrue("1.1.1.1" in blacklist)

        now += 59
        assertTrue("1.1.1.1" in blacklist)

        now += 2
        assertFalse("1.1.1.1" in blacklist)
        assertTrue(blacklist.entries().isEmpty())
    }

    @Test
    fun `onChange fires for every mutation so callers can persist`() {
        val blacklist = Blacklist(ttlSeconds = 60, clock = { 0 })
        var changes = 0
        blacklist.onChange = { changes++ }
        blacklist.add("1.1.1.1")
        blacklist.add("2.2.2.2")
        blacklist.remove("1.1.1.1")
        blacklist.clear()
        blacklist.clear() // no-op, no second notification
        assertEquals(4, changes)
    }

    @Test
    fun `a restored snapshot keeps working after a restart`() {
        val restored = Blacklist(ttlSeconds = 60, clock = { 10 }, initial = mapOf("1.1.1.1" to 40L))
        assertTrue("1.1.1.1" in restored)
        assertEquals(mapOf("1.1.1.1" to 40L), restored.entries())
    }
}
