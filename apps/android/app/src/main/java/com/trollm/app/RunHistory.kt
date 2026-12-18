package com.trollm.app

import android.content.Context
import java.io.File

internal data class RunSelectionReceipt(val runId: String, val screenKey: String?)

/** IDs remain discoverable independently of installed flow pins and UI lifetime. */
class RunHistory(context: Context) {
    private val preferences = context.applicationContext.getSharedPreferences("run-history", Context.MODE_PRIVATE)
    private val directory = File(context.applicationContext.filesDir, "trollm/runs")

    fun ids(): List<String> = RunIdentity.discover(
        preferences.getStringSet("ids", emptySet()) ?: emptySet(),
        directory.listFiles()?.filter { it.isDirectory }?.map { it.name } ?: emptyList(),
    )

    fun record(id: String, screenKey: String? = null) = synchronized(lock) {
        require(RunIdentity.valid(id))
        val ids = (preferences.getStringSet("ids", emptySet()) ?: emptySet()).toMutableSet()
        ids.add(id)
        check(preferences.edit().putStringSet("ids", ids).putString("selected", id)
            .putString("selected-screen", screenKey).commit()) {
            "Unable to persist run identity; recover it from run history"
        }
    }

    internal fun selectedReceipt(): RunSelectionReceipt? = synchronized(lock) {
        preferences.getString("selected", null)?.takeIf(RunIdentity::valid)?.let {
            RunSelectionReceipt(it, preferences.getString("selected-screen", null))
        }
    }
    fun selected(): String? = selectedReceipt()?.runId
    fun select(id: String?) = synchronized(lock) {
        require(id == null || RunIdentity.valid(id))
        val edit = preferences.edit().putString("selected", id)
        if (id == null || selected() != id) edit.remove("selected-screen")
        edit.apply()
    }

    companion object { private val lock = Any() }
}
