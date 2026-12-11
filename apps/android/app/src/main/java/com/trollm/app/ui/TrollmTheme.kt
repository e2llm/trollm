package com.trollm.app.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CutCornerShape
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

// The featured module and launcher share a dark solder-mask face in either system theme.
internal val BoardInk = Color(0xFF241824)
internal val BoardLabel = Color(0xFFFFF5F9)
internal val BoardMuted = Color(0xFFDECAD6)
internal val SignalPink = Color(0xFFFF599F)
internal val LedLime = Color(0xFFDAFF79)

private val LightColors = lightColorScheme(
    primary = Color(0xFFA70059), onPrimary = Color.White,
    primaryContainer = Color(0xFFFFD9E8), onPrimaryContainer = Color(0xFF5C0731),
    secondary = Color(0xFF77500B), onSecondary = Color.White,
    secondaryContainer = Color(0xFFFFE6BA), onSecondaryContainer = Color(0xFF513304),
    tertiary = Color(0xFF466017), onTertiary = Color.White,
    tertiaryContainer = Color(0xFFE1F3BB), onTertiaryContainer = Color(0xFF2C4306),
    background = Color(0xFFFFF6F9), onBackground = BoardInk,
    surface = Color(0xFFFFFCFD), onSurface = BoardInk,
    surfaceVariant = Color(0xFFF3E4EB), onSurfaceVariant = Color(0xFF614B58),
    surfaceDim = Color(0xFFE5D2DC), surfaceBright = Color(0xFFFFFCFD),
    surfaceContainerLowest = Color.White, surfaceContainerLow = Color(0xFFFCF0F5),
    surfaceContainer = Color(0xFFF8EAF1), surfaceContainerHigh = Color(0xFFF2E1E9),
    surfaceContainerHighest = Color(0xFFEBD8E2), surfaceTint = Color(0xFFA70059),
    outline = Color(0xFF876D7C), outlineVariant = Color(0xFFD9C4CF),
    inverseSurface = BoardInk, inverseOnSurface = BoardLabel, inversePrimary = SignalPink,
    error = Color(0xFFA8271B), onError = Color.White,
    errorContainer = Color(0xFFFFE3DB), onErrorContainer = Color(0xFF78190F),
)

private val DarkColors = darkColorScheme(
    primary = Color(0xFFFF82BC), onPrimary = Color(0xFF51022B),
    primaryContainer = Color(0xFF53253E), onPrimaryContainer = Color(0xFFFFD8E8),
    secondary = Color(0xFFFFC872), onSecondary = Color(0xFF432902),
    secondaryContainer = Color(0xFF49351A), onSecondaryContainer = Color(0xFFFFDBA3),
    tertiary = LedLime, onTertiary = Color(0xFF253800),
    tertiaryContainer = Color(0xFF334022), onTertiaryContainer = Color(0xFFDCF1B4),
    background = Color(0xFF171217), onBackground = BoardLabel,
    surface = Color(0xFF231C23), onSurface = BoardLabel,
    surfaceVariant = Color(0xFF3D303B), onSurfaceVariant = Color(0xFFD3BDCB),
    surfaceDim = Color(0xFF171217), surfaceBright = Color(0xFF443741),
    surfaceContainerLowest = Color(0xFF100D11), surfaceContainerLow = Color(0xFF201920),
    surfaceContainer = Color(0xFF2B202A), surfaceContainerHigh = Color(0xFF342933),
    surfaceContainerHighest = Color(0xFF40303D), surfaceTint = Color(0xFFFF82BC),
    outline = Color(0xFFAA8F9F), outlineVariant = Color(0xFF594550),
    inverseSurface = Color(0xFFF7E7EF), inverseOnSurface = BoardInk, inversePrimary = Color(0xFFA70059),
    error = Color(0xFFFFB4A6), onError = Color(0xFF5C160F),
    errorContainer = Color(0xFF58251E), onErrorContainer = Color(0xFFFFDAD0),
)

private val TrollmTypography = Typography(
    displaySmall = TextStyle(fontFamily = FontFamily.SansSerif, fontWeight = FontWeight.Black, fontSize = 36.sp, lineHeight = 40.sp, letterSpacing = (-1.5).sp),
    headlineMedium = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.ExtraBold, fontSize = 29.sp, lineHeight = 33.sp, letterSpacing = (-0.8).sp),
    headlineSmall = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.Bold, fontSize = 25.sp, lineHeight = 31.sp, letterSpacing = (-0.5).sp),
    titleLarge = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.Bold, fontSize = 20.sp, lineHeight = 26.sp, letterSpacing = (-0.3).sp),
    titleMedium = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 16.sp, lineHeight = 24.sp),
    titleSmall = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 14.sp, lineHeight = 20.sp),
    bodyLarge = TextStyle(fontFamily = FontFamily.Default, fontSize = 16.sp, lineHeight = 24.sp),
    bodyMedium = TextStyle(fontFamily = FontFamily.Default, fontSize = 14.sp, lineHeight = 21.sp),
    bodySmall = TextStyle(fontFamily = FontFamily.Default, fontSize = 12.sp, lineHeight = 18.sp),
    labelLarge = TextStyle(fontFamily = FontFamily.Default, fontWeight = FontWeight.SemiBold, fontSize = 14.sp, lineHeight = 20.sp),
    labelMedium = TextStyle(fontFamily = FontFamily.Monospace, fontWeight = FontWeight.SemiBold, fontSize = 12.sp, lineHeight = 16.sp),
    labelSmall = TextStyle(fontFamily = FontFamily.Monospace, fontWeight = FontWeight.SemiBold, fontSize = 11.sp, lineHeight = 16.sp),
)

internal fun trollmColors(dark: Boolean) = if (dark) DarkColors else LightColors

@Composable
fun TrollmTheme(darkTheme: Boolean = isSystemInDarkTheme(), content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = trollmColors(darkTheme),
        typography = TrollmTypography,
        shapes = Shapes(
            extraSmall = CutCornerShape(topEnd = 4.dp), small = CutCornerShape(topEnd = 5.dp),
            medium = CutCornerShape(topEnd = 8.dp, bottomStart = 3.dp),
            large = CutCornerShape(topEnd = 14.dp, bottomStart = 5.dp),
            extraLarge = CutCornerShape(topEnd = 20.dp, bottomStart = 8.dp),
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
