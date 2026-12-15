// SaveFerry for Android: the same Python engine and web UI as the desktop app,
// run by Chaquopy inside a foreground service, shown in a WebView.
plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

val gsVersionName = (project.findProperty("versionName") as String?) ?: "dev"
val gsVersionCode = ((project.findProperty("versionCode") as String?) ?: "1").toInt()

// The Python package lives at the repository root; copy it in for each build.
val copyPython by tasks.registering(Sync::class) {
    from(rootProject.file("../gamesync")) {
        exclude("**/__pycache__/**")
    }
    into(layout.buildDirectory.dir("python-src/gamesync"))
}
tasks.named("preBuild") { dependsOn(copyPython) }
// Chaquopy's own tasks read the copied sources, so they must run after the copy.
tasks.matching { it.name.contains("Python") && it.name != "copyPython" }.configureEach {
    dependsOn(copyPython)
}

android {
    namespace = "app.gamesync"
    compileSdk = 35

    defaultConfig {
        applicationId = "app.gamesync"
        minSdk = 26
        targetSdk = 35
        versionCode = gsVersionCode
        versionName = gsVersionName
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    signingConfigs {
        create("release") {
            val ks = System.getenv("GAMESYNC_KEYSTORE")
            if (ks != null && file(ks).exists()) {
                storeFile = file(ks)
                storePassword = System.getenv("GAMESYNC_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("GAMESYNC_KEY_ALIAS")
                keyPassword = System.getenv("GAMESYNC_KEY_PASSWORD")
            }
        }
    }
    buildTypes {
        release {
            isMinifyEnabled = false
            val rel = signingConfigs.getByName("release")
            signingConfig = if (rel.storeFile != null) rel else signingConfigs.getByName("debug")
        }
    }
    // The built-in Syncthing ships as jniLibs/<abi>/libsyncthing.so (placed there by CI, see
    // tools/fetch_syncthing.py). Android only lets an app run programs from its native-library
    // folder, and only if they are unpacked there at install time.
    packaging { jniLibs { useLegacyPackaging = true } }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

chaquopy {
    defaultConfig {
        version = "3.12"
        pyc { src = false }
    }
    sourceSets {
        getByName("main") {
            srcDir(layout.buildDirectory.dir("python-src").get().asFile)
        }
    }
}
