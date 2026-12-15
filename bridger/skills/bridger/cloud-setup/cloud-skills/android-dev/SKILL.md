---
name: android-dev
description: Create, build, troubleshoot, and install Android apps (Kotlin, Java, Jetpack Compose, Flutter, React Native, and Expo) by routing builds between the remote cloud VM (high CPU/RAM workloads) and the user's phone via AntiGem's proot-distro Ubuntu container (lightweight builds, ADB install, and on-device testing). Use whenever the user asks to create, compile, debug, sign, or install an Android app or APK.
---
# android-dev

Build, debug, and install Kotlin/Jetpack Compose, Flutter, and React Native Android apps by weighing the processing power and RAM required—offloading heavy builds to the remote cloud VM and running lightweight builds and on-device actions on the user's Android phone using AntiGem's proot-distro Ubuntu 24.04 container (`adev` and `adev-new`) via `bridger-core`.

## When to Use

- The user asks to scaffold, build, test, fix, or install an Android app (Kotlin/Compose, Java/XML, Flutter, React Native, or Expo).
- An Android Gradle, Flutter, NDK, CMake, or `adb install` error needs troubleshooting.
- The user wants to check or set up AntiGem's on-phone Android SDK environment.

## Execution Routing: Remote Cloud VM vs. Phone (Bridger)

Always weigh CPU, RAM, and device-access requirements before choosing where to build (unless the user explicitly specifies a target):

### 1. Remote Cloud VM (Cloud Sandbox — Higher CPU/RAM, Native x86-64)
Choose the remote cloud VM when the build is compute- or memory-heavy:
- **Release builds & AABs** (R8/ProGuard shrinking, minification, multi-ABI builds).
- **Native / cross-compiled workloads**: C++/NDK/CMake (`externalNativeBuild`), Rust FFI (e.g., Flutter + Rust), or full React Native New Architecture C++ builds.
- **Large or annotation-heavy projects**: Multi-module Gradle builds, heavy KSP/kapt code generation, or builds that risk Android OOM kills (`Gradle build daemon disappeared unexpectedly` / `Killed`).
- **Emulation-bound phone tasks**: Anything that requires slow `qemu-x86_64` emulation on the phone (such as Flutter release `gen_snapshot` or Hermes `hermesc`).
- **How to run**: Install JDK + Android command-line tools (`sdkmanager`, required `platforms;android-*`, `build-tools;*`) in the cloud VM, compile the APK/AAB, and either present it for download or upload it to Google Drive and hand off a lightweight `# MODE: bash` install step via `bridger-core`.

### 2. User's Phone (AntiGem via `bridger-core` — Lower CPU/RAM, Local Device Access)
Choose the phone when processing/RAM demand is light or local device access is required:
- **Lightweight incremental builds**: Small/medium debug APKs (`assembleDebug`, `flutter build apk --debug`) on an already-warmed local project.
- **Quick local tasks**: Scaffolding (`adev-new`), small edits, JVM unit tests, `flutter analyze`, or status checks.
- **On-device operations**: Installing APKs (`adb install -r` or `termux-open`), launching activities, reading `logcat`, taking screenshots, running the Metro bundler, or driving UI tests via `android_automation_mcp`.

### 3. Hybrid Workflow (Heavy Build + On-Device Install)
When a heavy build also needs to be installed or tested on the phone: compile the APK on the remote cloud VM, transfer the built `.apk` to Google Drive, and queue a lightweight `# MODE: bash` task via `bridger-core` to pull and `adb install -r` it on the phone.

## Bundled Reference Guides

Consult the matching guide under `references/` before starting framework-specific or on-phone troubleshooting work:

- `references/setup.md`: Installing missing SDK/Java/Flutter/Node/NDK components and how arm64 overrides work.
- `references/kotlin-compose.md`: Kotlin, Java, and Jetpack Compose templates, AGP 9 built-in Kotlin rules, dependencies, and release signing.
- `references/flutter.md`: Flutter arm64 builds, `qemu-x86_64` `gen_snapshot` release builds, and native plugins.
- `references/react-native.md`: React Native New Architecture (C++/NDK), Metro bundler on port 8081, Hermes `hermesc`, and Expo prebuild.
- `references/run-on-phone.md`: Installing APKs (`adb install -r` vs `termux-open`), launching activities, `logcat`, and screenshots.
- `references/troubleshooting.md`: Fixes for `aapt2`, `Exec format error`, OOM daemon kills, NDK/CMake, Flutter, and React Native errors.

## Core Phone-Build Rules

When building on the arm64 Android phone inside proot, follow these rules strictly:

1. **Execute via `bridger-core`**:
   - Use `# MODE: bash` (zero local agent tokens) for `adev` builds, `adev-new`, `adb`, and status checks.
   - Use `# REPLY: both` + `# CHAT: <chat_slug>` (Gmail Mode) for first-time Gradle, Flutter, or React Native builds (which take 5 to 15 minutes) so the turn does not time out.

2. **Check the environment first**:
   - Run `bash $PREFIX/share/antigem-android/android-setup.sh status` to check `container`, `base`, `java`, `sdk`, `launcher`, `flutter`, `flutter-release`, `node`, `ndk`, and `adb`.
   - If required parts report `no`, tell the user what is missing and recommend **AntiGem Settings -> Android Development** (or ask before running `android-setup.sh` from terminal: Kotlin/Java needs ~1 GB, Flutter ~1.6 GB more, React Native ~1.8 GB more).

3. **Keep projects in Termux home**:
   - Store projects under `~/AndroidProjects/<name>` or `~/projects/<name>`, never under `/sdcard` or `/storage/emulated/0` (Gradle and npm require Linux permissions, symlinks, and exec bits).
   - Never use `com.termux` as `applicationId` (it collides with installed Termux signatures on Android 14 and causes "package appears to be invalid").

4. **Arm64-v8a only**:
   - AntiGem's Gradle init script (`/root/.gradle/init.d/antigem-arm64.gradle`) and Flutter wrapper restrict builds to `arm64-v8a` for speed and compatibility. Do not add x86 or 32-bit ABIs to "fix" this. Only pass `ADEV_ALL_ABIS=1 adev ...` if the user explicitly needs multi-ABI output (or offload multi-ABI builds to the remote cloud VM).

5. **Work economically**:
   - **Build debug APKs by default on the phone.** Offload release builds (R8 shrinking and x86-64 `qemu` emulation for Flutter/Hermes) to the remote cloud VM unless the user explicitly asks to build release on-device.
   - **Never clean routinely.** Avoid `./gradlew clean`, `flutter clean`, deleting `build/` or `.cxx/`, or `android-setup.sh clean-cache` unless diagnosing a specific stale/corrupt build artifact or full disk.
   - **Batch edits before building.** Gradle's daemon exits when each `adev` command ends, so every `adev ./gradlew` call starts cold. Always pass `--console=plain` and inspect the first `e:`, `error:`, or `What went wrong` lines on failure.

## Quick Commands Reference

| Kind | Scaffold | Build (Debug APK) | Output APK |
| :--- | :--- | :--- | :--- |
| Kotlin / Compose | `adev-new compose ~/AndroidProjects/app` | `adev ./gradlew assembleDebug --console=plain` | `app/build/outputs/apk/debug/app-debug.apk` |
| Flutter | `adev-new flutter ~/AndroidProjects/app` | `adev flutter build apk --debug` | `build/app/outputs/flutter-apk/app-debug.apk` |
| React Native | `adev-new rn ~/AndroidProjects/app` | `cd android && adev ./gradlew assembleDebug --console=plain` | `android/app/build/outputs/apk/debug/app-debug.apk` |

- **Install with ADB connected**: `adb install -r <apk>` then `adb shell monkey -p <applicationId> -c android.intent.category.LAUNCHER 1`
- **Install without ADB**: `termux-open <apk>` (opens Android's package installer; can also be driven via `android_automation_mcp` if requested)
- **Keep `.antigem/run.json` updated**: Maintain build/install/run commands in `.antigem/run.json` so AntiGem's IDE Run button stays in sync.

## Gotchas

- Never assume x86-64 SDK binaries work on arm64: `aapt2` must use Termux's arm64 binary (`android.aapt2FromMavenOverride` in `/root/.gradle/gradle.properties`), and command-line tools must stay pinned to 21.0 (`sdkmanager`).
- Do not start a second Gradle or Flutter build on the phone while one is running; Android may kill both for OOM.
- In AGP 9 Compose apps, do not apply `org.jetbrains.kotlin.android` in `app/build.gradle.kts` (AGP 9 has built-in Kotlin; apply only `com.android.application` and `org.jetbrains.kotlin.plugin.compose`).
