package com.trollm.app.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Surface
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val LightColors = lightColorScheme(
    primary = Color(0xFF0D5E58), onPrimary = Color.White,
    primaryContainer = Color(0xFFDDEFE9), onPrimaryContainer = Color(0xFF103E38),
    secondary = Color(0xFF74530D), onSecondary = Color.White,
    secondaryContainer = Color(0xFFFAEED2), onSecondaryContainer = Color(0xFF60450C),
    tertiary = Color(0xFF325E39), onTertiary = Color.White,
    tertiaryContainer = Color(0xFFE4F0E3), onTertiaryContainer = Color(0xFF27482D),
    background = Color(0xFFF4F6F3), onBackground = Color(0xFF192320),
    surface = Color(0xFFFCFDFB), onSurface = Color(0xFF192320),
    surfaceVariant = Color(0xFFE5EBE7), onSurfaceVariant = Color(0xFF48564F),
    surfaceDim = Color(0xFFD7DFD9), surfaceBright = Color(0xFFFCFDFB),
    surfaceContainerLowest = Color.White, surfaceContainerLow = Color(0xFFF1F5F1),
    surfaceContainer = Color(0xFFEBF0EB), surfaceContainerHigh = Color(0xFFE6ECE7),
    surfaceContainerHighest = Color(0xFFDFE6E0), surfaceTint = Color(0xFF0D5E58),
    outline = Color(0xFF68766E), outlineVariant = Color(0xFFCCD5CE),
    inverseSurface = Color(0xFF29332E), inverseOnSurface = Color(0xFFF0F5F0),
    inversePrimary = Color(0xFF8BD9CC),
    error = Color(0xFFA32C2A), onError = Color.White,
    errorContainer = Color(0xFFFDEDEC), onErrorContainer = Color(0xFF85201F),
)

private val DarkColors = darkColorScheme(
    primary = Color(0xFF8BD9CC), onPrimary = Color(0xFF093B35),
    primaryContainer = Color(0xFF1B4039), onPrimaryContainer = Color(0xFFCDF0E7),
    secondary = Color(0xFFE8CA87), onSecondary = Color(0xFF3E2C07),
    secondaryContainer = Color(0xFF40351E), onSecondaryContainer = Color(0xFFF3D797),
    tertiary = Color(0xFFA7D7AF), onTertiary = Color(0xFF163820),
    tertiaryContainer = Color(0xFF263D2B), onTertiaryContainer = Color(0xFFC4E9CA),
    background = Color(0xFF111815), onBackground = Color(0xFFE7EEE7),
    surface = Color(0xFF1B231F), onSurface = Color(0xFFE7EEE7),
    surfaceVariant = Color(0xFF303C35), onSurfaceVariant = Color(0xFFB9C7BC),
    surfaceDim = Color(0xFF111815), surfaceBright = Color(0xFF364139),
    surfaceContainerLowest = Color(0xFF0D120F), surfaceContainerLow = Color(0xFF18201B),
    surfaceContainer = Color(0xFF1E2822), surfaceContainerHigh = Color(0xFF27322B),
    surfaceContainerHighest = Color(0xFF303C34), surfaceTint = Color(0xFF8BD9CC),
    outline = Color(0xFF8A9A8E), outlineVariant = Color(0xFF46534A),
    inverseSurface = Color(0xFFE2EAE2), inverseOnSurface = Color(0xFF243028),
    inversePrimary = Color(0xFF0D5E58),
    error = Color(0xFFFFB4B0), onError = Color(0xFF5C1314),
    errorContainer = Color(0xFF4F282A), onErrorContainer = Color(0xFFFFDAD7),
)

private val TrollmTypography = Typography(
    headlineMedium = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 28.sp, lineHeight = 36.sp),
    headlineSmall = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 24.sp, lineHeight = 32.sp),
    titleLarge = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 20.sp, lineHeight = 28.sp),
    titleMedium = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 16.sp, lineHeight = 24.sp),
    titleSmall = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 14.sp, lineHeight = 20.sp),
    bodyLarge = TextStyle(fontFamily = FontFamily.Default, fontSize = 16.sp, lineHeight = 24.sp),
    bodyMedium = TextStyle(fontFamily = FontFamily.Default, fontSize = 14.sp, lineHeight = 21.sp),
    bodySmall = TextStyle(fontFamily = FontFamily.Default, fontSize = 12.sp, lineHeight = 18.sp),
    labelLarge = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 14.sp, lineHeight = 20.sp),
    labelMedium = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 12.sp, lineHeight = 16.sp),
    labelSmall = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 11.sp, lineHeight = 16.sp),
)

@Composable
fun TrollmTheme(darkTheme: Boolean = isSystemInDarkTheme(), content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = if (darkTheme) DarkColors else LightColors,
        typography = TrollmTypography,
        shapes = Shapes(
            extraSmall = RoundedCornerShape(12.dp), small = RoundedCornerShape(12.dp),
            medium = RoundedCornerShape(12.dp), large = RoundedCornerShape(12.dp),
            extraLarge = RoundedCornerShape(16.dp),
        ),
    ) {
        Surface(modifier = Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            // Apply once around the existing screens; inset padding consumes the
            // covered area so the keyboard and system bars do not double-pad it.
            Box(Modifier.fillMaxSize().safeDrawingPadding().imePadding(), contentAlignment = Alignment.TopCenter) {
                Box(Modifier.widthIn(max = 720.dp).fillMaxSize()) { content() }
            }
        }
    }
}
