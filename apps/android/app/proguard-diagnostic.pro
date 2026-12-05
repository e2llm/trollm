# JNA and UniFFI refer to names/fields at the native ABI boundary.
-keep class com.sun.jna.** { *; }
-keep class uniffi.trollm_uniffi.** { *; }

# Tink's compile-time annotations are absent from the Android runtime graph.
-dontwarn com.google.errorprone.annotations.CanIgnoreReturnValue
-dontwarn com.google.errorprone.annotations.CheckReturnValue
-dontwarn com.google.errorprone.annotations.Immutable
-dontwarn com.google.errorprone.annotations.RestrictedApi
-dontwarn javax.annotation.Nullable
-dontwarn javax.annotation.concurrent.GuardedBy

# JNA retains desktop AWT entry points that Android never calls.
-dontwarn java.awt.Component
-dontwarn java.awt.GraphicsEnvironment
-dontwarn java.awt.HeadlessException
-dontwarn java.awt.Window
