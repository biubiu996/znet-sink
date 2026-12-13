#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH="$HOME/.cargo/bin:$PATH"
cd "$(dirname "$0")/.."
root="$PWD"
profile=$1
selection=$2
tauri_flags=()
case "$profile" in
  debug)
    evidence=android-debug-host-evidence
    kind=debug
    variant=Debug
    original=app-universal-debug.apk
    tauri_flags=(--debug)
    ;;
  release)
    evidence=android-host-evidence
    kind=unsigned
    variant=Release
    original=app-universal-release-unsigned.apk
    ;;
  *) echo 'Expected debug or release build profile' >&2; exit 1 ;;
esac

rows=$(node scripts/android-build-target.mjs --build-rows "$selection" "$profile")
targets=() triples=() abis=() arches=()
while read -r target triple abi arch; do
  targets+=("$target") triples+=("$triple") abis+=("$abi") arches+=("$arch")
done <<< "$rows"
csv() { local IFS=,; printf '%s' "$*"; }
format=${abis[0]}
license_target=${triples[0]}
if [[ "$selection" == universal ]]; then
  format=universal
  license_target=universal
fi

: "${ANDROID_HOME:?Android SDK required}"
: "${ANDROID_NDK_HOME:?Pinned Android NDK required}"
: "${JAVA_HOME:?JDK required}"
export NDK_HOME="$ANDROID_NDK_HOME"
source scripts/android-plugin-toolchain.sh
# AWS-LC's locked source includes ARM64 Android bindings; the other ABIs
# generate their own using the pinned external CLI, without changing Cargo.lock.
bindgen_version=$(node scripts/android-build-target.mjs --bindgen-version "$selection" "$profile")
if [[ -n "$bindgen_version" ]]; then
  if ! command -v bindgen >/dev/null || [[ "$(bindgen --version)" != "bindgen $bindgen_version" ]]; then
    echo "This Android format requires bindgen-cli $bindgen_version (cargo install --locked --version $bindgen_version bindgen-cli)." >&2
    exit 1
  fi
fi
test -x "$JAVA_HOME/bin/java"
test -x "$JAVA_HOME/bin/javac"
test -x "$JAVA_HOME/bin/keytool"
tools="$ANDROID_HOME/build-tools/35.0.0"
test -x "$tools/apksigner"
test -x "$tools/aapt"
test -d "$ANDROID_HOME/platforms/android-36"
if ! test -f ../core/Cargo.toml; then
  echo 'Missing sibling Zero Core checkout at ../core/Cargo.toml' >&2
  exit 1
fi
if test -e "$evidence"; then
  echo "Move the previous $evidence directory before a new run; stale success evidence must not be reused." >&2
  exit 1
fi
state=$(mktemp -d "${ZNET_DEBUG_STATE_PARENT:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}}/znet-android.XXXXXXXX")
trap 'rm -rf -- "$state"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export ANDROID_USER_HOME="$state/android-user"
unset ANDROID_SDK_HOME ANDROID_PREFS_ROOT
export GRADLE_USER_HOME="$state/gradle"
mkdir -p "$ANDROID_USER_HOME" "$GRADLE_USER_HOME" "$evidence"
printf '%s\n' 'org.gradle.daemon=false' > "$GRADLE_USER_HOME/gradle.properties"

export CARGO_INCREMENTAL=0 PYTHONDONTWRITEBYTECODE=1
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-2}"
export CARGO_PROFILE_DEV_DEBUG=0
export ZNET_PRODUCT_FEATURES="${ZNET_PRODUCT_FEATURES:-tool-dns,tool-route,tool-node-probe}"
runtime_features="${ZNET_MOBILE_RUNTIME_FEATURES:-socks5,http,mixed,vless,hysteria2,shadowsocks,trojan,vmess,mieru,dns,wireguard}"
runtime_manifest=src-tauri/crates/mobile-runtime/Cargo.toml
runtime_target_dir="${CARGO_TARGET_DIR:-$root/src-tauri/crates/mobile-runtime/target}"
# Do not write developer paths into retained command logs.
redact() { sed -E 's@/Users/[^[:space:]"<>]+@[local-path]@g'; }
export PATH="$HOME/.cargo/bin:$PATH"
cargo fetch --manifest-path src-tauri/Cargo.toml --locked 2>&1 | redact
cargo fetch --manifest-path "$runtime_manifest" --locked 2>&1 | redact
python3 "scripts/test-$kind-android-apk.py" 2>&1 | redact | tee "$evidence/verifier-tests.log"
pnpm test:licenses 2>&1 | redact | tee "$evidence/license-tests.log"
pnpm build 2>&1 | redact | tee "$evidence/frontend-build.log"

inventory_dir="$state/rust-inventories"
mkdir "$inventory_dir"
for triple in "${triples[@]}"; do
  node scripts/license-rust.mjs --target "$triple" --profile "$profile" \
    --features "$ZNET_PRODUCT_FEATURES" --extra-manifest "$runtime_manifest" \
    --extra-features "$runtime_features" --output "$inventory_dir/$triple.json" 2>&1 | redact
done
export ZNET_LICENSE_INVENTORY="$inventory_dir"
if [[ "$selection" != universal ]]; then
  export ZNET_LICENSE_INVENTORY="$inventory_dir/$license_target.json"
fi
export ZNET_REQUIRE_LICENSE_INVENTORY=1
export TAURI_ZNET_LICENSE_INVENTORY="$ZNET_LICENSE_INVENTORY"
export TAURI_ZNET_REQUIRE_LICENSE_INVENTORY="$ZNET_REQUIRE_LICENSE_INVENTORY"
export ZNET_LICENSE_FRONTEND="$root/build/license-inventory.frontend.json"
export ORG_GRADLE_PROJECT_znetLicenseMergeScript="$root/scripts/license-native-merge.mjs"
export ORG_GRADLE_PROJECT_znetLicenseCargoInventory="$ZNET_LICENSE_INVENTORY"
export ORG_GRADLE_PROJECT_znetLicenseFrontendInventory="$ZNET_LICENSE_FRONTEND"
export ORG_GRADLE_PROJECT_znetLicenseMaterialsCache="$root/resources/licenses/authoritative-materials.json"
export ORG_GRADLE_PROJECT_znetLicenseConfiguration="universal${variant}RuntimeClasspath"
export ORG_GRADLE_PROJECT_znetLicenseTarget="$license_target"
# Keep the standalone unit-test invocation aligned with Tauri's Gradle build.
export ORG_GRADLE_PROJECT_abiList="$(csv "${abis[@]}")"
export ORG_GRADLE_PROJECT_archList="$(csv "${arches[@]}")"
export ORG_GRADLE_PROJECT_targetList="$(csv "${targets[@]}")"
node scripts/install-license-android-hook.mjs
test ! -e "$ANDROID_USER_HOME/debug.keystore"

jni_libs_dir=src-tauri/gen/android/app/src/main/jniLibs
# Remove only build-owned stale runtime libraries, not unrelated JNI files.
for existing_dir in "$jni_libs_dir"/*; do
  if [[ -d "$existing_dir" && ",$ORG_GRADLE_PROJECT_abiList," != *",${existing_dir##*/},"* ]]; then
    rm -f -- "$existing_dir/libznet_mobile_runtime.so"
    rmdir -- "$existing_dir" 2>/dev/null || true
  fi
done
for index in "${!targets[@]}"; do
  triple=${triples[index]}
  abi=${abis[index]}
  cargo build --manifest-path "$runtime_manifest" --locked --release --target "$triple" \
    --target-dir "$runtime_target_dir" --features "$runtime_features" \
    2>&1 | redact | tee -a "$evidence/mobile-runtime-build.log"
  mkdir -p "$jni_libs_dir/$abi"
  cp -f "$runtime_target_dir/$triple/release/libznet_mobile_runtime.so" "$jni_libs_dir/$abi/"
done

apk_dir="src-tauri/gen/android/app/build/outputs/apk/universal/$profile"
rm -f -- "$apk_dir/$original" "$apk_dir/$original.idsig"
# Build the packaged frontend rather than connecting to a dev server. It was
# already built above so its exact license inventory can be passed to Gradle.
pnpm tauri android build ${tauri_flags[@]+"${tauri_flags[@]}"} --apk --target "${targets[@]}" --ci \
  --config '{"build":{"beforeBuildCommand":"","devUrl":null}}' 2>&1 | redact | tee "$evidence/$kind-build.log"
git diff --exit-code -- src-tauri/Cargo.lock src-tauri/tauri.android.conf.json src-tauri/gen/android/app/build.gradle.kts
(
  cd src-tauri/gen/android
  ./gradlew ":app:testUniversal${variant}UnitTest" ":znet-native-io:test${variant}UnitTest" --no-daemon
) 2>&1 | redact | tee "$evidence/host-tests.log"
mkdir "$evidence/host-test-results"
cp -R "src-tauri/gen/android/app/build/test-results/testUniversal${variant}UnitTest" \
  "src-tauri/crates/native-io/android/build/test-results/test${variant}UnitTest" "$evidence/host-test-results/"

apk="$evidence/znet-sink-android-$format-$kind.apk"
receipt="$evidence/$kind-verification.json"
if [[ "$profile" == release ]]; then
  test ! -e "$ANDROID_USER_HOME/debug.keystore"
  test ! -e "$apk_dir/$original.idsig"
else
  test -f "$ANDROID_USER_HOME/debug.keystore"
fi
cp "$apk_dir/$original" "$apk"
python3 "scripts/verify-$kind-android-apk.py" "$apk" --build-tools "$tools" \
  --expected-commit "$(git rev-parse HEAD)" --expected-abis "$ORG_GRADLE_PROJECT_abiList" --receipt "$receipt"
if [[ "$profile" == debug ]]; then
  "$JAVA_HOME/bin/keytool" -exportcert -alias androiddebugkey -storepass android \
    -keystore "$ANDROID_USER_HOME/debug.keystore" -file "$state/development-certificate.der" > /dev/null
  python3 - "$state/development-certificate.der" "$receipt" "$evidence/development-certificate.sha256" <<'PY'
import hashlib, json, pathlib, sys
certificate = hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest()
receipt = json.loads(pathlib.Path(sys.argv[2]).read_text())
if certificate != receipt['signature']['certificateSha256']:
    raise ValueError('APK signer differs from this build development key')
pathlib.Path(sys.argv[3]).write_text(certificate + '\n')
PY
fi
node scripts/license-artifact.mjs --apk "$apk" --profile "$profile" --frontend "$ZNET_LICENSE_FRONTEND" \
  --output "$evidence/license-inventory.actual.json" --receipt "$evidence/license-artifact-receipt.json"
"$tools/aapt" dump badging "$apk" > "$evidence/package-badging.txt"
if [[ "$profile" == release ]]; then
  "$tools/aapt" dump xmltree "$apk" AndroidManifest.xml > "$evidence/package-manifest.txt"
fi
(cd "$evidence" && shasum -a 256 "${apk##*/}" > SHA256SUMS)
# The EXIT trap removes private Android/Gradle state, including the Debug key.
