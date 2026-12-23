package com.trollm.app

import uniffi.trollm_uniffi.FlowInfo

enum class AppPage { LIBRARY, FLOW, CONNECTIONS, IMPORT, MORAY, GENIE_PROFILE, FROZEN_REPLAY, EDITOR, PERSONAL_WORKSPACE, BENCHMARK }

/** Navigation is passive. A flow keeps its UI state while visiting Connections. */
data class AppNavigation(
    val page: AppPage = AppPage.LIBRARY,
    val flow: FlowInfo? = null,
    val runId: String? = null,
    val runScreenKey: String? = null,
    val sourceInstallation: String? = null,
    val sourceAssociation: String? = null,
    val connectionServer: String? = null,
    val connectionEndpoint: String? = null,
    val returnToFlow: Boolean = false,
    val sharedDraft: String? = null,
    val editorFlowSha: String? = null,
    val editorInstallation: String? = null,
    val personalInstallation: String? = null,
    val selectionBound: Boolean = false,
) {
    fun connections(server: String? = null, endpoint: String? = null): AppNavigation =
        if (page == AppPage.FLOW) copy(
            page = AppPage.CONNECTIONS, connectionServer = server,
            connectionEndpoint = endpoint, returnToFlow = true,
        ) else AppNavigation(
            page = AppPage.CONNECTIONS, connectionServer = server, connectionEndpoint = endpoint,
        )

    fun frozenReplay(fromFlow: Boolean): AppNavigation =
        if (fromFlow && page == AppPage.FLOW) copy(page = AppPage.FROZEN_REPLAY, returnToFlow = true)
        else if (page == AppPage.FROZEN_REPLAY) this
        else AppNavigation(page = AppPage.FROZEN_REPLAY)

    fun back(): AppNavigation = if (returnToFlow) {
        copy(page = AppPage.FLOW, connectionServer = null, connectionEndpoint = null, returnToFlow = false,
            editorFlowSha = null, editorInstallation = null)
    } else AppNavigation()

    fun started(id: String): AppNavigation {
        require(page == AppPage.FLOW && flow != null && runScreenKey != null)
        require(RunIdentity.valid(id))
        return copy(runId = id, sharedDraft = null)
    }

    /** A genuine selection recorded after an older draft snapshot takes precedence. */
    fun reconcileSelectedRun(id: String?, selectedScreenKey: String? = null): AppNavigation =
        if (id != null && RunIdentity.valid(id) && runId == null &&
            (!selectionBound || selectedScreenKey == runScreenKey) &&
            (page == AppPage.FLOW || (page == AppPage.CONNECTIONS && returnToFlow))) {
            savedRun(id)
        } else this

    /** Values supported by Android's saved-instance-state registry; no credentials. */
    fun savedValues(): List<Any?> = listOf(
        page.name, flow?.sha256, flow?.id, flow?.version?.toLong(), runId, runScreenKey,
        sourceInstallation, sourceAssociation, connectionServer, connectionEndpoint, returnToFlow, sharedDraft,
        editorFlowSha, editorInstallation, personalInstallation, selectionBound,
    )

    fun editRevision(flowSha: String, installation: String): AppNavigation {
        require(page == AppPage.FLOW && runId != null)
        require(validEditorPins(flowSha, installation))
        return copy(page = AppPage.EDITOR, returnToFlow = true, editorFlowSha = flowSha, editorInstallation = installation)
    }

    companion object {
        private fun validEditorPins(flowSha: String?, installation: String?): Boolean {
            val pin = Regex("[a-f0-9]{64}")
            return (flowSha == null && installation == null) ||
                (flowSha != null && installation != null && pin.matches(flowSha) && pin.matches(installation))
        }

        fun editor(flowSha: String? = null, installation: String? = null): AppNavigation {
            require(validEditorPins(flowSha, installation))
            return AppNavigation(page = AppPage.EDITOR, editorFlowSha = flowSha, editorInstallation = installation)
        }

        fun savedRun(id: String): AppNavigation {
            require(RunIdentity.valid(id))
            return AppNavigation(page = AppPage.FLOW, runId = id, runScreenKey = "run:$id")
        }

        fun flow(
            info: FlowInfo, key: String, installation: String? = null, association: String? = null,
            personalInstallation: String? = null,
        ): AppNavigation {
            require(personalInstallation == null || installation == null && personalFlowId(info.id) &&
                validEditorPins(info.sha256, personalInstallation))
            return AppNavigation(page = AppPage.FLOW, flow = info, runScreenKey = key,
                sourceInstallation = installation, sourceAssociation = association,
                personalInstallation = personalInstallation, selectionBound = true)
        }

        fun restore(values: List<Any?>): AppNavigation = runCatching {
            require(values.size in 11..16)
            val page = AppPage.valueOf(values[0] as String)
            val sha = values[1] as String?
            val flow = sha?.let {
                val version = values[3] as Long
                require(version in 0..UInt.MAX_VALUE.toLong())
                FlowInfo(sha256 = it, id = values[2] as String, version = version.toUInt())
            }
            val runId = values[4] as String?
            require(runId == null || RunIdentity.valid(runId))
            val key = values[5] as String?
            val returning = values[10] as Boolean
            if (page == AppPage.FLOW || returning) {
                require(!key.isNullOrBlank() && (flow != null || runId != null))
            }
            require(!returning || page == AppPage.CONNECTIONS || page == AppPage.FROZEN_REPLAY || page == AppPage.EDITOR)
            val editorFlow = values.getOrNull(12) as String?
            val editorPin = values.getOrNull(13) as String?
            require(validEditorPins(editorFlow, editorPin))
            require(page == AppPage.EDITOR || editorFlow == null)
            val personalPin = values.getOrNull(14) as String?
            val sourcePin = values[6] as String?
            require(personalPin == null || sourcePin == null && flow != null && personalFlowId(flow.id) && validEditorPins(flow.sha256, personalPin))
            AppNavigation(page, flow, runId, key, sourcePin, values[7] as String?,
                values[8] as String?, values[9] as String?, returning, values.getOrNull(11) as String?, editorFlow, editorPin,
                personalPin, values.getOrNull(15) as Boolean? ?: false)
        }.getOrDefault(AppNavigation())
    }
}
