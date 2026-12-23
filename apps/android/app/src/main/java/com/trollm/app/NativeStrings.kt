package com.trollm.app

import android.app.Application
import android.app.LocaleManager
import android.content.Context
import android.content.res.Configuration
import android.content.res.Resources
import android.os.LocaleList
import android.view.View
import java.text.Bidi
import androidx.annotation.PluralsRes
import androidx.annotation.StringRes
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.neverEqualPolicy
import androidx.compose.runtime.setValue
import java.util.Locale

/**
 * Android owns the display locale. Retain application resources only and notify
 * Compose when Android changes them, including changes from system settings.
 * Presentation helpers also run in plain JVM tests with their English fallback.
 */
class TrollmApplication : Application() {
    override fun onCreate() {
        super.onCreate()
        NativeStrings.refresh(this)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        NativeStrings.refresh(this)
    }
}

internal object NativeStrings {
    var resources: Resources? by mutableStateOf(null, neverEqualPolicy())
        private set

    fun refresh(context: Context) {
        resources = context.applicationContext.resources
    }
}

/** Only call for native UI messages. Protocol and authored data use their original values. */
internal fun nativeString(
    @StringRes id: Int, vararg arguments: Any?, english: String? = null, englishOnly: Boolean = false,
): String {
    val resources = NativeStrings.resources
    if (resources == null || englishOnly) {
        val fallback = checkNotNull(english) { "Android resources are unavailable" }
        return if (arguments.isEmpty()) fallback else String.format(Locale.ROOT, fallback, *arguments)
    }
    if (arguments.isEmpty()) return resources.getString(id)
    val rtl = resources.configuration.layoutDirection == View.LAYOUT_DIRECTION_RTL
    val displayArguments = arguments.map { value ->
        if (value is CharSequence) isolateDisplayValue(value.toString(), rtl) else value
    }.toTypedArray()
    return resources.getString(id, *displayArguments)
}

/**
 * Isolate interpolated native display values from adjacent localized prose.
 * Ordinary ASCII identifiers and numbers remain left-to-right even in RTL.
 * User prose receives first-strong direction. Callers keep the raw value for
 * text input, clipboard and export.
 */
internal fun isolateDisplayValue(value: String, rtl: Boolean): String {
    if (value.isEmpty() || !rtl && !Bidi.requiresBidi(value.toCharArray(), 0, value.length)) return value
    val isolate = if (value.all { it.code in 0x20..0x7e }) '\u2066' else '\u2068'
    return "$isolate$value\u2069"
}

/** Resource identity plus original arguments for UI feedback retained across a locale change. */
data class NativeMessage(
    @StringRes val id: Int?,
    val arguments: List<Any?> = emptyList(),
    val english: String? = null,
) {
    fun text(): String = id?.let { nativeString(it, *arguments.toTypedArray(), english = english) } ?: checkNotNull(english)

    internal fun englishText(): String = id?.let {
        nativeString(it, *arguments.toTypedArray(), english = english, englishOnly = true)
    } ?: checkNotNull(english)
}

internal fun nativeMessage(@StringRes id: Int, vararg arguments: Any?, english: String? = null): NativeMessage =
    NativeMessage(id, arguments.toList(), english)

/** App-owned validation retains the resource identity and original arguments.
 * Exception diagnostics remain stable for non-UI callers and historical records. */
internal class NativeValidationException(val presentation: NativeMessage) :
    IllegalArgumentException(presentation.englishText())

internal fun requireNative(condition: Boolean, @StringRes id: Int, vararg arguments: Any?, english: String) {
    if (!condition) throw NativeValidationException(nativeMessage(id, *arguments, english = english))
}

internal fun validationUiError(failure: Throwable, fallback: NativeMessage): UiError {
    val owned = (failure as? NativeValidationException)?.presentation
    val presentation = owned ?: fallback
    return UiError(presentation.englishText(),
        if (owned == null) failure.message ?: failure.javaClass.simpleName else null,
        listOf(presentation))
}

internal fun nativeQuantity(@PluralsRes id: Int, count: Int, englishOne: String, englishOther: String): String =
    NativeStrings.resources?.getQuantityString(id, count, count) ?: String.format(
        Locale.ROOT, if (count == 1) englishOne else englishOther, count,
    )

internal fun nativeDisplayLocale(): Locale = NativeStrings.resources?.configuration?.locales?.get(0) ?: Locale.getDefault()

internal fun selectedAppLanguage(context: Context): String? =
    context.getSystemService(LocaleManager::class.java).applicationLocales
        .let { if (it.isEmpty) null else it[0].toLanguageTag() }

internal fun selectAppLanguage(context: Context, tag: String?) {
    context.getSystemService(LocaleManager::class.java).applicationLocales =
        tag?.let(LocaleList::forLanguageTags) ?: LocaleList.getEmptyLocaleList()
}
