package com.trollm.app

import android.content.Context

// A confirmed benchmark cleanup reads overrides under this same lock.
internal val modelReferenceLock = Any()

fun flowSetupOverrideStore(context: Context): FlowSetupOverrideStore {
    val preferences = context.applicationContext.getSharedPreferences("flow-setup-overrides-v1", Context.MODE_PRIVATE)
    return FlowSetupOverrideStore(
        read = { key -> preferences.getString(key, null) },
        write = { key, value ->
            synchronized(modelReferenceLock) {
                val edit = preferences.edit()
                if (value == null) edit.remove(key) else edit.putString(key, value)
                edit.commit()
            }
        },
    )
}
