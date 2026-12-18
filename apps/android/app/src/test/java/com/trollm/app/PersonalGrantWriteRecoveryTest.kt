package com.trollm.app

import org.junit.Assert.*
import org.junit.Test

class PersonalGrantWriteRecoveryTest {
    private val grant = PersonalGrant(PersonalIdentity("https://workspace.example", "a".repeat(64), null, "b".repeat(64)),
        "personal-" + "1".repeat(32), "2".repeat(32), "3".repeat(32), "4".repeat(32), "5".repeat(64))

    private class Preferences {
        var memory: String? = null
        var durable: String? = null
        var fail = false
        fun read() = memory
        fun write(value: String): Boolean {
            memory = value // Android commit can fail after updating its memory map.
            if (fail) return false
            durable = value
            return true
        }
    }

    @Test fun failed_clear_keeps_retry_identity_and_blocks_authorized_use() {
        val recovery = PersonalGrantWriteRecovery()
        val prefs = Preferences()
        recovery.pair(prefs::read, prefs::write, grant, PersonalOperation())
        prefs.fail = true
        assertEquals("LOCAL_PAIRING_CLEAR_FAILED", assertThrows(PersonalFailure::class.java) {
            recovery.clear(prefs::read, prefs::write, grant.generation)
        }.reason)
        val failedValue = prefs.memory
        assertEquals(grant.encode(), prefs.durable)
        assertTrue(recovery.requiresRemoval())
        assertEquals(grant.generation, recovery.current(prefs::read)?.generation)
        assertThrows(PersonalFailure::class.java) { recovery.withGrant(prefs::read, grant.generation) { fail("Pull used uncertain grant") } }
        prefs.fail = false
        assertEquals(grant.deviceId, recovery.clear(prefs::read, prefs::write, grant.generation)?.deviceId)
        assertNotEquals(failedValue, prefs.durable) // force a fresh disk write
        assertFalse(recovery.requiresRemoval())
        assertNull(PersonalGrantWriteRecovery().current { prefs.durable })
    }

    @Test fun failed_pair_and_failed_cleanup_never_appear_as_usable_grant() {
        val recovery = PersonalGrantWriteRecovery()
        val prefs = Preferences().apply { fail = true }
        assertEquals("LOCAL_PAIRING_WRITE_FAILED", assertThrows(PersonalFailure::class.java) {
            recovery.pair(prefs::read, prefs::write, grant, PersonalOperation())
        }.reason)
        assertNull(prefs.durable)
        assertTrue(recovery.requiresRemoval())
        assertThrows(PersonalFailure::class.java) { recovery.clear(prefs::read, prefs::write, grant.generation) }
        assertThrows(PersonalFailure::class.java) { recovery.withGrant(prefs::read, grant.generation) { fail("Uncertain pairing used") } }
        prefs.fail = false
        assertEquals(grant.generation, recovery.clear(prefs::read, prefs::write, grant.generation)?.generation)
        assertNull(recovery.current(prefs::read))
    }
}
