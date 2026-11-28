plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "com.echopersona.echo"
    compileSdk = 35
    defaultConfig {
        applicationId = "com.echopersona.echo"
        minSdk = 29          // Android 10+
        targetSdk = 35
        versionCode = 13
        versionName = "0.4.0"
    }
    buildTypes {
        release {
            // R8 shrinks and optimizes the code (28 MB of unused library code in the debug build) and drops unused resources:
            // a smaller install, less to load at start-up, less memory. Signed with the debug key: sideloaded on two family devices.
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            signingConfig = signingConfigs.getByName("debug")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { compose = true }
    packaging { resources { excludes += setOf("/META-INF/{AL2.0,LGPL2.1}", "/META-INF/*.version", "/kotlin/**", "**/*.kotlin_builtins", "DebugProbesKt.bin") } }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.fragment:fragment-ktx:1.8.5")
    implementation("androidx.biometric:biometric:1.1.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    val camerax = "1.4.1"
    implementation("androidx.camera:camera-core:$camerax")
    implementation("androidx.camera:camera-camera2:$camerax")
    implementation("androidx.camera:camera-lifecycle:$camerax")
    implementation("androidx.camera:camera-view:$camerax")
    // The camera's live video: the tablet's own hardware H.264 decoder through AndroidX Media3 (ExoPlayer), fed by an OkHttp connection to Echo Link
    val media3 = "1.4.1"
    implementation("androidx.media3:media3-exoplayer:$media3")
    implementation("androidx.media3:media3-ui:$media3")
    implementation("androidx.media3:media3-datasource-okhttp:$media3")
    // QR scanning by Google Play services (no camera permission for this app; runs on the device)
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
    // Document scanner by Google Play services: finds the edges, straightens, cleans up, several pages, gallery import
    implementation("com.google.android.gms:play-services-mlkit-document-scanner:16.0.0")
}
