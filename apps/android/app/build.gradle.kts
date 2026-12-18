import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "cl.vigiadigital.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "cl.vigiadigital.app"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
        // AppAuth recibe la respuesta de Keycloak en cl.vigiadigital.app:/oauth2redirect
        manifestPlaceholders["appAuthRedirectScheme"] = "cl.vigiadigital.app"
    }

    // Clave de firma fija, para que cada APK nuevo se instale encima del anterior. En
    // GitHub Actions viene de los secretos ANDROID_FIRMA_BASE64 y ANDROID_FIRMA_CLAVE (ver
    // apps/android/README.md). Sin ella, Gradle usa una llave de depuración de un solo uso.
    signingConfigs {
        val archivo = System.getenv("VIGIA_FIRMA_ARCHIVO")?.trim()
        val clave = System.getenv("VIGIA_FIRMA_CLAVE")?.trim()
        if (!archivo.isNullOrEmpty() && !clave.isNullOrEmpty()) {
            create("vigia") {
                storeFile = file(archivo)
                storeType = "pkcs12"
                storePassword = clave
                keyAlias = "vigia"
                keyPassword = clave
            }
        }
    }

    buildTypes {
        getByName("debug") {
            signingConfigs.findByName("vigia")?.let { signingConfig = it }
        }
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        viewBinding = true
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.activity:activity-ktx:1.9.3")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("com.google.android.material:material:1.12.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.6.3")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("net.openid:appauth:0.11.1")

    testImplementation("junit:junit:4.13.2")
}
