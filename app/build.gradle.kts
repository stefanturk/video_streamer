plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}
android {
    namespace = "org.videostreamer.app"
    compileSdk = 35
    defaultConfig {
        applicationId = "org.videostreamer.app"
        minSdk = 31
        targetSdk = 35
        versionCode = 18
        versionName = "0.18a"
    }
    compileOptions { sourceCompatibility = JavaVersion.VERSION_17; targetCompatibility = JavaVersion.VERSION_17 }
    kotlinOptions { jvmTarget = "17" }
    testOptions { unitTests.isReturnDefaultValues = true }
}
configurations.all {
    // srtdroid 1.10.1 pulls androidx.core 1.17 (needs AGP 8.9 / compileSdk 36); pin the version our AGP 8.7.3 supports.
    resolutionStrategy.force("androidx.core:core:1.15.0", "androidx.core:core-ktx:1.15.0")
}
dependencies {
    val camerax = "1.4.1"
    implementation("androidx.camera:camera-core:$camerax")
    implementation("androidx.camera:camera-camera2:$camerax")
    implementation("androidx.camera:camera-lifecycle:$camerax")
    implementation("androidx.camera:camera-video:$camerax")
    implementation("androidx.lifecycle:lifecycle-service:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("io.github.thibaultbee.srtdroid:srtdroid-core:1.9.5")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
