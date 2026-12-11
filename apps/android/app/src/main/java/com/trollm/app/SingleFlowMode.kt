package com.trollm.app

import android.content.Context
import androidx.activity.result.ActivityResultLauncher
import android.app.KeyguardManager
import android.content.Intent

internal class SingleFlowStore(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("single-flow-mode", Context.MODE_PRIVATE)

    fun configured(): Boolean = prefs.contains(KEY)
    fun read(): SingleFlowSelection? = prefs.getString(KEY, null)?.let(SingleFlowSelection::decode)

    fun save(selection: SingleFlowSelection) {
        check(prefs.edit().putString(KEY, selection.encode()).commit()) { "Could not save single-flow settings." }
    }

    fun clear() {
        check(prefs.edit().remove(KEY).commit()) { "Could not exit single-flow mode." }
    }

    companion object {
        private const val KEY = "selection"
    }
}

internal fun deviceCredentialReady(context: Context): Boolean =
    context.getSystemService(KeyguardManager::class.java).isDeviceSecure

@Suppress("DEPRECATION")
internal fun requestOwnerCredential(context: Context, launcher: ActivityResultLauncher<Intent>): Boolean {
    val keyguard = context.getSystemService(KeyguardManager::class.java)
    if (!keyguard.isDeviceSecure) return false
    val prompt = keyguard.createConfirmDeviceCredentialIntent("Exit single-flow mode", "Confirm the device screen lock.")
    if (prompt == null) return false
    launcher.launch(prompt)
    return true
}
