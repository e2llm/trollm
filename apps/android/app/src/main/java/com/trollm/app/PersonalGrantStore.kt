package com.trollm.app

import android.content.Context
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import java.util.UUID

/** A failed SharedPreferences.commit may already have changed its in-memory map.
 * Keep the exact uncertain grant for a retry, and refuse its use until removal succeeds. */
internal class PersonalGrantWriteRecovery {
    private var pendingRemoval: PersonalGrant? = null
    private val cleared = Regex("cleared:[a-f0-9-]{36}")

    fun current(read: () -> String?): PersonalGrant? = pendingRemoval ?: read()?.let {
        if (cleared.matches(it)) null else PersonalGrant.parse(it)
    }
    fun requiresRemoval() = pendingRemoval != null

    fun pair(read: () -> String?, write: (String) -> Boolean, grant: PersonalGrant, operation: PersonalOperation) {
        operation.requireLive()
        check(current(read) == null)
        pendingRemoval = grant
        if (!runCatching { write(grant.encode()) }.getOrDefault(false)) throw PersonalFailure("LOCAL_PAIRING_WRITE_FAILED")
        pendingRemoval = null
    }

    fun clear(read: () -> String?, write: (String) -> Boolean, expectedGeneration: String): PersonalGrant? {
        val grant = current(read) ?: return null
        if (grant.generation != expectedGeneration) throw PersonalFailure("GRANT_CHANGED")
        pendingRemoval = grant
        // Write a fresh tombstone on every attempt. A previous failed commit may
        // have removed the grant from memory, so an identical remove can be a no-op.
        if (!runCatching { write("cleared:${UUID.randomUUID()}") }.getOrDefault(false)) {
            throw PersonalFailure("LOCAL_PAIRING_CLEAR_FAILED")
        }
        pendingRemoval = null
        return grant
    }

    fun <T> withGrant(read: () -> String?, generation: String, action: (PersonalGrant) -> T): T {
        if (requiresRemoval()) throw PersonalFailure("LOCAL_PAIRING_CLEAR_FAILED")
        val grant = current(read)?.takeIf { it.generation == generation } ?: throw PersonalFailure("GRANT_CHANGED")
        return action(grant)
    }

    fun reset() { pendingRemoval = null }
}

/** One owner-selected, project-scoped authorization in a separate encrypted store. */
internal class PersonalGrantStore(context: Context) : PersonalCustody {
    private val prefs = EncryptedSharedPreferences.create(
        context, STORE,
        MasterKey.Builder(context).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
    )
    private fun read() = prefs.getString(KEY, null)
    private fun write(value: String) = prefs.edit().putString(KEY, value).commit()

    override fun current(): PersonalGrant? = synchronized(lock) { recovery.current(::read) }
    override fun requiresRemoval(): Boolean = synchronized(lock) { recovery.requiresRemoval() }
    override fun pair(grant: PersonalGrant, operation: PersonalOperation) = synchronized(lock) {
        recovery.pair(::read, ::write, grant, operation)
    }
    override fun clear(expectedGeneration: String): PersonalGrant? = synchronized(lock) {
        recovery.clear(::read, ::write, expectedGeneration)
    }
    override fun <T> withGrant(generation: String, action: (PersonalGrant) -> T): T = synchronized(lock) {
        recovery.withGrant(::read, generation, action)
    }

    companion object {
        private const val STORE = "trollm_personal_workspace"
        private const val KEY = "grant"
        private val lock = Any()
        private val recovery = PersonalGrantWriteRecovery()

        /** Owner may explicitly clear only a damaged personal store. Other stores use the same master key. */
        fun removeDamaged(context: Context) = synchronized(lock) {
            check(context.deleteSharedPreferences(STORE)) { "Could not clear personal authorization" }
            recovery.reset()
        }
    }
}
