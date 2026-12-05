# NativeBridge ABI Compatibility & Per-App ABI Alignment

- **Status**: Implemented for `x86_64` cells in `android/selinux-compat/selinux_compat.c` (`libdroidloom_selinux_compat.so`).

## Problem Statement

On `x86_64` Droidloom with the Teto ARM64 NativeBridge enabled (`ro.product.cpu.abilist=x86_64,arm64-v8a`), apps installed as `arm64-v8a` run their native JNI/ELF libraries under Berberis (`ApplicationInfo.primaryCpuAbi == "arm64-v8a"`), while the ART JVM runs natively on `x86_64`.

As a result, Java APIs such as `android.os.Build.CPU_ABI` and `android.os.Build.SUPPORTED_ABIS[0]`, as well as direct `android.os.SystemProperties.get("ro.product.cpu.abi")` queries, still report `"x86_64"` inside an `arm64-v8a` app process. Apps or cross-platform engines that inspect these values either look for `x86_64` assets inside an `arm64-v8a` package or disable native ARM64 playback/plugin components altogether.

### Observed Cases

#### 1. NetEase Cloud Music (`com.netease.cloudmusic` 9.6.30, `arm64-v8a`)

1. Its video player entrypoint (`RemoteVideoPlayer`) constructs `MediaPlayerProxy`, whose constructor reflects `android.os.SystemProperties.get("ro.product.cpu.abi", "arm")`.
2. When that string contains `"x86"`, `MediaPlayerProxy` returns early leaving `mCurMediaPlayer == null` (skipping both `necmMediaPlayer` and `SysMediaPlayer` creation).
3. Subsequent `setDataSourceAsync()` calls leave the state at `STATUS_PREPARING`, while `prepareAsync()`, `setSurface()`, `setDecoderType()`, and `start()` become silent no-ops, causing video playback to hang indefinitely in a loading state even though audio playback works.

#### 2. Fennec (`org.mozilla.fennec_fdroid` 160.0.1)

1. F-Droid publishes both `arm64-v8a` (`versionCode=1600120`) and `x86_64` (`versionCode=1600110`) for `org.mozilla.fennec_fdroid` 160.0.1. Because F-Droid picks the highest compatible `versionCode` rather than `SUPPORTED_ABIS` preference order, it installed `1600120` (`arm64-v8a`).
2. `GeckoLoader` sets `MOZ_ANDROID_CPU_ABI` from `android.os.Build.CPU_ABI` (`"x86_64"`), then loads `libxul.so` (`arm64-v8a`) under Berberis.
3. During startup, `Preferences::Init()` reads `getenv("MOZ_ANDROID_CPU_ABI")` and attempts to load `x86_64/greprefs.js` from `assets/omni.ja`. However, the `arm64-v8a` APK only packages `arm64-v8a/greprefs.js` and `defaults/pref/arm64-v8a/geckoview-prefs.js`.
4. `Preferences::Init()` fails, `Preferences::GetInstanceForService()` returns `nullptr` (mapped by XPCOM to `NS_ERROR_OUT_OF_MEMORY` / `0x8007000e`), leaving `sPreferences == nullptr` and causing a deterministic `SIGSEGV` (`si_addr=0x8`) in `Preferences::InitializeUserPrefs()`.

## Recommended Practice for Dual-ABI Apps

Whenever an upstream application publishes a native `x86_64` APK (including Fennec on F-Droid), prefer the native `x86_64` build instead of running the `arm64-v8a` build under translation.

- In F-Droid, select the `x86_64` version (`1600110` for Fennec `160.0.1`) and enable **Ignore updates** if the `arm64-v8a` variant carries a higher `versionCode`.
- Native `x86_64` avoids binary translation overhead and double-JIT issues (e.g., SpiderMonkey ARM64 JIT translated by Berberis) for browsers and heavy runtime engines.

## System-Level Per-App ARM64 ABI View Alignment

### Goal

Provide a consistent `arm64-v8a` ABI view for **ARM64-only apps** running under Berberis/Teto across both `SystemProperties` and `android.os.Build` without patching `framework.jar` or modifying the system boot image.

### Strict Scoping Requirement

Per-app ABI alignment **must apply only** inside app processes whose NativeBridge runtime is initialized for `"arm64"` (`uid >= 10000`, `DROIDLOOM_CELL` present, and `InitializeNativeBridge(..., "arm64")` / `NativeBridgeInitialized()` active).

It **must never** affect:
- `system_server` or platform services (`uid < 10000`)
- App stores / package installers running natively (F-Droid, Aurora, Play, etc.) — otherwise stores would stop offering native `x86_64` builds
- Pure-Java/Kotlin apps (`NativeBridgeInitialized() == false`)
- Native `x86_64` apps (`primaryCpuAbi == "x86_64"`, `NativeBridgeInitialized() == false`)

### Implementation (`libdroidloom_selinux_compat.so`)

`android/selinux-compat/selinux_compat.c` is already preloaded via `LD_PRELOAD` on `x86_64` cells (`exported.x86_64.map.txt`, isolated from `aarch64` standalone builds):

1. **Bionic property alignment**: Interposes `__system_property_read_callback` (`LIBC_O`), `__system_property_read` (`LIBC`), and `__system_property_get` (`LIBC`). When called inside an initialized `"arm64"` app process, queries for `ro.product.cpu.abi`, `ro.product.cpu.abilist`, `ro.product.cpu.abilist64`, `ro.system.product.cpu.abilist{,64}`, and `ro.vendor.product.cpu.abilist{,64}` return `"arm64-v8a"`.
2. **`android.os.Build` field alignment**: Interposes `InitializeNativeBridge(JNIEnv*, const char*)` (`LIBNATIVEBRIDGE_1`). After calling the real `libnativebridge.so` initializer for `"arm64"`, updates `android.os.Build`'s static fields (`CPU_ABI = "arm64-v8a"`, `CPU_ABI2 = ""`, `SUPPORTED_ABIS = ["arm64-v8a"]`, `SUPPORTED_64_BIT_ABIS = ["arm64-v8a"]`) via JNI (`art/runtime/art_field-inl.h` explicitly marks `android.os.Build` fields write-protected/modifiable via JNI `SetStaticObjectField`), avoiding any `framework.jar` or boot-image rebuild.

### Limitations

- **Scope of fix**: Resolves Java-vs-native ABI view mismatches (`SystemProperties` and `android.os.Build`). It does **not** fix Berberis instruction translation gaps, self-modifying/JIT `W^X` faults (`SEGV_ACCERR`), or anti-cheat / integrity checks.
