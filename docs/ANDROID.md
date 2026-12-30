# Android Builds

Android builds run inside Docker containers using the `android` image variant.

---

## Image Variant

```
ghcr.io/<IMAGE_NAMESPACE>/unity-builder:<unity-version>-android-<tooling-version>
```

Example: `ghcr.io/<IMAGE_NAMESPACE>/unity-builder:6000.0.26f1-android-v2.0.0`

Base: `unityci/editor:6000.0.26f1-android-3`

Includes: Unity Editor, Android SDK, Android NDK, JDK, Gradle

> **Image must be published first.** If no image has been built for your Unity version, consumer builds will fail with an image-not-found error. See [IMAGE_LIFECYCLE.md](IMAGE_LIFECYCLE.md#bootstrap) for the bootstrap process.

---

## Workflow Usage

Android builds run in `unity-pipeline.yml`, called by the consumer's numbered entry
workflows (`templates/consumer-10-build-development.yml`, `consumer-11-build-release.yml`).
Put `Android` in the environment's `BUILD_PLATFORMS` repository variable, or pick it in
the dispatch form:

```bash
gh workflow run "Build / Development" --ref develop -f platform=Android
```

The build type decides the artifact: a development build is an APK, a release build
(Build / Release) an App Bundle.

Setup: [CONSUMER_SETUP.md](CONSUMER_SETUP.md). Variables: [REPOSITORY_VARIABLES.md](REPOSITORY_VARIABLES.md).

---

## BuildConfig Fields

See [BUILD_CONFIG.md](BUILD_CONFIG.md#android-object) for full reference.

| Field | Notes |
|---|---|
| `applicationId` | Must match your Play Console application ID exactly |
| `buildAppBundle` | `true` for Play Store, `false` for sideloading/Firebase |
| `architecture` | `ARM64` for modern devices; `All` only for x86 emulators |
| `keystoreMode` | `custom` for production signing, `debug` for dev/test |
| `symbolExport` | Enable `public` or `debugging` for Crashlytics |

---

## Signing

### Debug Signing (development)

When `keystoreMode` is `debug`, Unity uses the Android debug keystore from the SDK inside the container. No secrets required. Not suitable for Play Store.

### Custom Signing (staging/production)

Required secrets:
```
ANDROID_KEYSTORE_BASE64      # base64-encoded .jks or .keystore
ANDROID_KEYSTORE_PASSWORD    # keystore password
ANDROID_KEY_ALIAS            # key alias
ANDROID_KEY_PASSWORD         # key password
```

The signing step runs as a post-container operation. The keystore is decoded to a temporary file, used for signing, and deleted.

### Generating a Keystore

```bash
keytool -genkey -v \
  -keystore my-release-key.keystore \
  -alias my-key-alias \
  -keyalg RSA \
  -keysize 2048 \
  -validity 10000
```

Encode for GitHub secret:
```bash
base64 -w 0 my-release-key.keystore
```

---

## Build Output

| `buildAppBundle` | Output | Use Case |
|---|---|---|
| `true` | `*.aab` | Google Play Store |
| `false` | `*.apk` | Sideloading, Firebase App Distribution |

Output location: `Builds/Android/`

---

## Crashlytics Symbols

Native crashes (IL2CPP, Burst, Unity) show function names in Firebase Crashlytics only
when it has the build's symbols. Unity writes them next to the APK/AAB as
`<name>[-<version>-v<code>].symbols.zip` when the Android build profile (or Player
Settings) has **Debug Symbols** set to `Public` or `Debugging` with the zip format. Symbols
are not packed into the APK, so they do not change its size.

Set `crashlytics-symbols: true` on `unity-pipeline.yml` and every Android build uploads
its zip after delivery, on the runner that built it:

| Needs | Where |
|---|---|
| `FIREBASE_SERVICE_ACCOUNT_JSON` with role **Firebase Crash Symbol Uploader** | secret (App Distribution uses the same account) |
| `ANDROID_PACKAGE_NAME` | variable, optional: the Crashlytics link of the Discord message for an AAB build (an APK's package is read from its manifest) |
| `FIREBASE_APP_ID_ANDROID` = `mobilesdk_app_id` of `google-services.json` | variable |
| `FIREBASE_PROJECT_ID` | variable, optional: the Firebase project the Crashlytics link opens. Set it when the service account belongs to another project than the app |
| Node.js or the `firebase` CLI on the runner | the job runs `actions/setup-node`; `FIREBASE_TOOLS_VERSION` pins the npx version |

The step never fails the build: a missing zip, missing credentials or a refused upload
is a warning, and the job summary says `Crashlytics symbols: not uploaded` with the reason.

---

## Google Play quality

The Play Console warns about a bundle that is not optimised, and may show the game less often
([thresholds](https://developer.android.com/google/play/vitals/code-optimization): 25% each, for games with 50 MB of DEX code or more).
Every AAB build checks its own bundle with `scripts/android/check_play_quality.py`: a gap is a warning in the
job summary and never fails the build. `scripts/release/check_store_setup.py` reads the same settings from the
project, without a build. To check a bundle by hand:

```bash
python3 scripts/android/check_play_quality.py --artifact Game.aab
```

Players download none of the added metadata: symbols and the R8 mapping make only the uploaded file bigger.

| Gap | Fix in the Unity project |
|---|---|
| Native debug symbols | Release build profile: Debug Symbols `Public`, format with **zip** (Crashlytics) and **App Bundle** (Play Console): `m_DebugSymbolLevel: 2`, `m_DebugSymbolFormat: 7` |
| R8 is off | Minify > Release in the release profile **and in the one testers get**, or nobody tests the code that ships. Add the rules below first |
| R8 is on, but under 25% | A plugin's rule keeps too much. Look for `-keep class com.google.android.gms.internal.** { *; }` and other wide rules in `proguard.txt` of each `.aar`; known: the MAX Vungle adapter |
| Density splits | `launcherTemplate.gradle`: `density { enableSplit true }`. Unity writes `false` |

**launcherTemplate.gradle.** Copy it from the project's **own** Unity version
(`PlaybackEngines/AndroidPlayer/Tools/GradleTemplates/`) to `Assets/Plugins/Android/`, never from another game: it changes
with Unity. Unity uses it because the file exists. Then make two changes, and repeat them after a Unity upgrade:

```groovy
release {
    minifyEnabled **MINIFY_RELEASE**
    optimization {
        keepRules {
            // Only with the MAX Vungle adapter: one of its rules keeps all of com.google.android.gms.internal.
            ignoreFrom 'com.applovin.mediation:vungle-adapter'
        }
    }
```

```groovy
density {
    enableSplit true
}
```

**proguard-user.txt.** R8 cannot see Java that C# calls by name (`AndroidJavaClass`, `AndroidJavaObject`,
`AndroidJavaProxy`), so it renames or removes it, and the feature fails only on a phone. Most SDKs ship their own rules.
These do not, or not completely; take the blocks of the plugins the game has to `Assets/Plugins/Android/proguard-user.txt`:

```proguard
# Readable line numbers in Java stack traces.
-keepattributes SourceFile,LineNumberTable

# Google Play Games plugin (its own games.txt misses gamessignin and playergameevent).
-keep class com.google.games.bridge.** { *; }
-keep class com.google.android.gms.games.** { *; }
-keep class com.google.android.gms.nearby.** { *; }
-keep class com.google.android.gms.tasks.** { *; }
-keep class com.google.android.gms.common.api.** { *; }
-keep class com.google.android.gms.common.ConnectionResult { *; }
-keep class com.google.android.gms.common.GooglePlayServicesUtil { *; }
-keep class com.google.android.gms.common.data.DataBufferUtils { *; }

# Unity IAP.
-keep class com.android.billingclient.api.** { *; }

# Advertising ID.
-keep class com.google.android.gms.ads.identifier.** { *; }

# The other rules of the MAX Vungle adapter, needed once ignoreFrom is set.
-keepattributes Signature,*Annotation*
-keep class com.vungle.ads.** { *; }
-keep class * implements com.google.gson.TypeAdapterFactory
-keep class * implements com.google.gson.JsonSerializer
-keep class * implements com.google.gson.JsonDeserializer
-dontwarn com.moat.**
-dontwarn okio.**
-dontwarn org.codehaus.mojo.animal_sniffer.IgnoreJRERequirement
```

After turning R8 on, play on a real phone: sign-in, cloud save, a purchase, an ad of each network, vibration.
Crashlytics then shows Java frames with short names; the Play Console shows the real ones. First used with Unity 6000.7,
Android Gradle plugin 9.1.1 and Vungle adapter 7.x; an older plugin may not know `ignoreFrom`.

---

## Local Android Build

```bash
python3 scripts/docker/run_unity_container.py \
  --project-path . \
  --unity-version 6000.0.26f1 \
  --target-platform Android \
  --environment development \
  --build-config-path BuildConfig
```

---

## Android SDK/NDK Versions

SDK and NDK versions are pinned in the Docker image. Check the image manifest for installed versions.

If your project requires different versions, update `docker/variants/android.Dockerfile` and rebuild the image. Do not install SDK components at build time.

---

## Troubleshooting

**"Keystore was tampered with, or password was incorrect"**
Verify `ANDROID_KEYSTORE_PASS` matches the keystore. Test locally: `keytool -list -v -keystore decoded.keystore`

**"Gradle build failed: SDK location not found"**
The Android SDK is pre-installed in the Docker image. If using a custom image, verify `ANDROID_SDK_ROOT` is set.

**"IL2CPP build failed: NDK not found"**
The NDK is pre-installed in the android variant image. Verify the image variant is `android`.

**"minSdkVersion X is lower than NDK's minimum"**
Upgrade `minSdkVersion` in BuildConfig to match the NDK minimum (usually 21).
