# Shared by the diagnostic and optimized ordinary releases. JNA looks up
# native entry points, callbacks and Structure fields by their exact names.
# The generated UniFFI interface and these annotations belong to that ABI.
-keepattributes RuntimeVisibleAnnotations,RuntimeVisibleParameterAnnotations,AnnotationDefault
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
