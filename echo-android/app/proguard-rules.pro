# Echo (com.echopersona.echo) release rules. R8 handles Compose, OkHttp, coroutines and Play services through their own consumer rules.
# Keep line numbers in crash reports without keeping names.
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile
# OkHttp's optional TLS providers are not on Android: do not warn.
-dontwarn org.bouncycastle.**
-dontwarn org.conscrypt.**
-dontwarn org.openjsse.**
