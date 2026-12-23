package com.trollm.app

/** App-private file and effective settings shown by the confirmation dialog. */
internal data class ModelCheckSelection(
    val label: String,
    val model: ModelRequirement,
    val verifiedPath: String,
    val customSlot: String? = null,
) {
    val displayLabel: String get() = customSlot?.let {
        nativeString(R.string.review_custom_model, it, english = "%1\$s (custom model)")
    } ?: label

    fun configuration(): String = FlowSetup(
        title = "On-device model check",
        description = null,
        inputLabel = null,
        inputPlaceholder = null,
        models = mapOf("reasoner" to model),
        connections = emptyMap(),
    ).configuration(mapOf("reasoner" to verifiedPath))
}
