# Android application host

This is the generated Tauri Android application, retained as reviewable source.
It includes the actual native document plugin through Cargo/Tauri mobile plugin
metadata. Generated plugin bindings, private machine paths and build products
remain ignored. Android minimum SDK is 24; the arm64 build covers the Galaxy S8
CPU architecture, while Galaxy S8 operation still requires device acceptance.

The activity applies native system-bar/cutout/keyboard insets and dispatches
cancelable `mobile:back` to the host shell before exiting a root page. A visible
keyboard is hidden before navigating. Closing the UI does not issue a VPN stop
command or own any future native runtime service. Device
behavior, including Samsung keyboard/gesture combinations, remains unvalidated.

Release signing remains unset. The separate Debug variant uses a temporary SDK
development key, the `.debug` application ID suffix and a Debug label. The shared
build helper deletes that key on exit and never uploads it. The unsigned Release
artifact is not directly installable and is not a signed distribution.
Package verification checks the VPN service declarations and native runtime
libraries. It does not prove that VPN forwarding works on a device.

Use a JDK (17 or 21), SDK platform 36, build tools 35.0.0, NDK 27.3.13750724,
the selected Rust targets, a compatible sibling `../core` checkout, and the
repository's locked pnpm dependencies. Set `ANDROID_HOME`, `ANDROID_NDK_HOME`
and `JAVA_HOME`, then build with the verification helpers:

```sh
export PATH="$HOME/.cargo/bin:$PATH"
ZNET_ANDROID_TARGET=universal bash scripts/build-android-unsigned.sh
ZNET_ANDROID_DEBUG_TARGET=universal bash scripts/build-android-debug.sh
```

| Local target | APK format | Rust targets |
| --- | --- | --- |
| `aarch64` (default) | `arm64-v8a` | `aarch64-linux-android` |
| `armv7` | `armeabi-v7a` | `armv7-linux-androideabi` |
| `x86_64` | `x86_64` | `x86_64-linux-android` |
| `universal` | `universal` | All three above |
| `i686` (Debug only) | `x86` | `i686-linux-android` |

Non-arm64 formats (including `universal`) need CMake (3.19 or newer), host `libclang` and the pinned
`cargo install --locked --version 0.72.1 bindgen-cli` for AWS-LC bindings. This
does not change either Cargo lockfile. Set `LIBCLANG_PATH` if the host library
is not found automatically.

Both libraries are built and checked for every included ABI. The helpers write
`znet-sink-android-<format>-<debug|unsigned>.apk` and verification evidence in
`android-debug-host-evidence/` or `android-host-evidence/`. Move existing evidence
before another run. Gradle's `universal` flavor name is not proof of a fat APK;
the requested ABI list determines the flavor's contents.

Tauri generates the plugin projects and invokes the selected Gradle variant.
Avoid re-running
`android init` over reviewed host changes: it regenerates project files. The
Gradle wrapper has the official 8.14.3 distribution SHA-256 pinned. Private
profiles are excluded from Android backup. The generic file-opening provider
is confined to native document staging; the document plugin's own provider
adds byte budgets, read-only grants, expiry checks and native cleanup.

`android-debug-host.yml` and `android-unsigned-host.yml` are manual workflows.
`apk_formats=all` builds the four mainstream formats in separate jobs. Select
one format to build only that format. `zero_core_ref` resolves once for the whole
matrix; use a commit SHA to reproduce that Core input. Each format has its own
artifact. The summary artifact contains `SHA256SUMS` and `android-apk-manifest.json`
only, and is produced only after every requested APK and receipt passes. These
workflows do not publish a release, install the APK, or claim device or VPN
acceptance.

Local contract suites: `python3 scripts/test-debug-android-apk.py`,
`python3 scripts/test-unsigned-android-apk.py`, and
`python3 scripts/test-android-multi-apk-ci.py` (PyYAML required; set
`ANDROID_NDK_HOME` to exercise the real compiler wrappers).

### Signed tag releases

The tag release workflow publishes `znet-sink-<version>-android-<format>.apk`
for the three mainstream ABIs and `universal`. It also publishes
`znet-sink-<version>-android-SHA256SUMS.txt` and `android-apk-manifest.json`.
The full tag version (without `v`) is used for filenames and `versionName`.
The manual unsigned workflow is not a publication source.

Configure `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`,
`ANDROID_KEY_ALIAS`, and `ANDROID_KEY_PASSWORD` as GitHub Actions secrets before
creating a release tag. Keep the same production signing key across formats
and future updates. If `feat/android-mobile-core` is incompatible, set the
repository variable `ANDROID_ZERO_CORE_REF` to a reviewed compatible commit
before starting the release. Keep this value unchanged when retrying a tag.

The release job stages signing material privately and checks the final APK
signatures and certificate identity before upload. The draft remains a draft
unless GitHub reports the exact Android asset hashes and all four desktop
updater platforms are present. Use `python3 scripts/test-release-android-apk.py`
with the pinned SDK and `JAVA_HOME` for an offline signing and promotion-gate
test using disposable keys. This test never calls GitHub.

The frontend currently targets Chromium 111 or newer. API 24 alone does not
prove WebView compatibility. Before Wry loads the application URL, the host
checks the active WebView UA; old or unidentified engines have JavaScript
disabled and show a native, scrollable explanation. It offers the actual
WebViewCompat-discovered provider's application details, an explicit recheck and
UI close. It does not guess a package name or grant permissions. Provider
updates may require the OS to restart the app. Original Galaxy S8 firmware and
actual provider-update behavior remain unvalidated.

For the installable development host and USB/Chrome inspection procedure, see
[the Debug guide](../../../../docs/gui/android-debug-usb-v0.0.3.md).
