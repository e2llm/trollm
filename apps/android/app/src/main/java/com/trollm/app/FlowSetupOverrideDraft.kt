package com.trollm.app

data class ModelOverrideDraft(
    val url: String,
    val sha256: String,
    val sizeBytes: String,
    val ctx: String,
    val temperature: String,
    val topP: String,
) {
    fun applyTo(default: ModelRequirement): ModelRequirement = default.copy(
        url = url, sha256 = sha256,
        sizeBytes = sizeBytes.toLongOrNull() ?: throw NativeValidationException(nativeMessage(R.string.expected_byte_size_must_be_a_positive, english = "Expected byte size must be a positive whole number.")),
        ctx = ctx.toIntOrNull() ?: throw NativeValidationException(nativeMessage(R.string.context_must_be_a_positive_whole_number, english = "Context must be a positive whole number.")),
        temperature = temperature.toDoubleOrNull() ?: throw NativeValidationException(nativeMessage(R.string.enter_a_numeric_temperature, english = "Enter a numeric temperature.")),
        topP = topP.toDoubleOrNull() ?: throw NativeValidationException(nativeMessage(R.string.enter_a_numeric_topp, english = "Enter a numeric topP.")),
    ).also { it.validate() }

    companion object {
        fun from(model: ModelRequirement) = ModelOverrideDraft(model.url, model.sha256, model.sizeBytes.toString(),
            model.ctx.toString(), model.temperature.toString(), model.topP.toString())
    }
}
