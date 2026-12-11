package com.trollm.app

import org.json.JSONObject
import uniffi.trollm_uniffi.FlowInfo

internal data class SingleFlowSelection(
    val flow: FlowInfo,
    val installation: String,
    val allowIncoming: Boolean,
    val allowOutgoing: Boolean,
    val allowRemote: Boolean,
    val attempt: String? = null,
    val runId: String? = null,
) {
    fun encode(): String = JSONObject().put("version", 1)
        .put("flow", flow.sha256).put("id", flow.id).put("revision", flow.version.toLong())
        .put("installation", installation).put("receive", allowIncoming).put("send", allowOutgoing)
        .put("remote", allowRemote).put("attempt", attempt).put("run", runId).toString()

    companion object {
        private val digest = Regex("[a-f0-9]{64}")

        fun decode(raw: String): SingleFlowSelection {
            val value = JSONObject(raw)
            require(value.getInt("version") == 1)
            val sha = value.getString("flow").also { require(digest.matches(it)) }
            val installation = value.getString("installation").also { require(digest.matches(it)) }
            val revision = value.getLong("revision").also { require(it in 0..UInt.MAX_VALUE.toLong()) }
            val token = (value.opt("attempt") as? String)?.also { require(RunIdentity.valid(it)) }
            val run = (value.opt("run") as? String)?.also { require(RunIdentity.valid(it) && token != null) }
            return SingleFlowSelection(FlowInfo(sha, value.getString("id"), revision.toUInt()), installation,
                value.getBoolean("receive"), value.getBoolean("send"), value.getBoolean("remote"), token, run)
        }
    }
}
