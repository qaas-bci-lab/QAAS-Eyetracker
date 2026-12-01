plugins { id("com.android.application"); id("org.jetbrains.kotlin.android") }
android {
    namespace = "org.qaas.eyetracker"
    compileSdk = 35
    defaultConfig {
        applicationId = "org.qaas.eyetracker"
        minSdk = 26
        targetSdk = 35
        versionCode = 2026120103
        versionName = "2026.12.01.3"
        ndk { abiFilters += listOf("arm64-v8a") }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildTypes { release { isMinifyEnabled = false } }
    // Preserve the monotonic version code of installed Python-client releases.
    lint { warning += "HighAppVersionCode" }
}
dependencies { implementation("androidx.documentfile:documentfile:1.0.1") }
