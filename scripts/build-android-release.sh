#!/usr/bin/env bash
# Separate unsigned build from signing so Cargo/Gradle never see release secrets.
set +x
set -euo pipefail
umask 077
export PATH="$HOME/.cargo/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1
unset ANDROID_KEYSTORE_BASE64
# Keep the values in this shell, but do not forward them to unrelated tools.
export -n ANDROID_KEYSTORE_PATH ANDROID_KEYSTORE_PASSWORD ANDROID_KEY_ALIAS ANDROID_KEY_PASSWORD
cd "$(dirname "$0")/.."
if [[ $# != 3 || $2 != --version || ( $1 != build && $1 != sign ) ]]; then
  echo 'Usage: bash scripts/build-android-release.sh {build|sign} --version <tag version>' >&2
  exit 2
fi
phase=$1
version=$3
target=${ZNET_ANDROID_TARGET:-aarch64}
if [[ -n ${GITHUB_REF_NAME:-} && "$GITHUB_REF_NAME" != "v$version" ]]; then
  echo 'Android release version does not match the release tag' >&2
  exit 1
fi
node scripts/version-manifests.mjs check "$version" "$(git rev-list --count HEAD)"
core_commit=$(git -C ../core rev-parse HEAD)
if [[ -n ${ZERO_CORE_COMMIT:-} && "$ZERO_CORE_COMMIT" != "$core_commit" ]]; then
  echo 'Android release Core checkout differs from the matrix plan' >&2
  exit 1
fi
if [[ "$phase" == build ]]; then
  unset ANDROID_KEYSTORE_BASE64 ANDROID_KEYSTORE_PATH ANDROID_KEYSTORE_PASSWORD ANDROID_KEY_ALIAS ANDROID_KEY_PASSWORD
  exec bash scripts/build-android-unsigned.sh
fi

: "${ANDROID_HOME:?Android SDK required}"
: "${JAVA_HOME:?JDK required}"
for name in ANDROID_KEYSTORE_PATH ANDROID_KEYSTORE_PASSWORD ANDROID_KEY_ALIAS ANDROID_KEY_PASSWORD; do
  if [[ -z ${!name:-} ]]; then echo "Missing required Android signing input: $name" >&2; exit 1; fi
done
tools="$ANDROID_HOME/build-tools/35.0.0"
spec=$(node scripts/android-build-target.mjs --format "$target" release)
format=$(node -p 'JSON.parse(process.argv[1]).format' "$spec")
abis=$(node -p 'JSON.parse(process.argv[1]).targets.map(t=>t.abi).join(",")' "$spec")
commit=$(git rev-parse HEAD)
unsigned="android-host-evidence/znet-sink-android-$format-unsigned.apk"
output=android-release-evidence
if [[ -e "$output" ]]; then echo 'Move previous Android release evidence before signing' >&2; exit 1; fi
state=$(mktemp -d "${ANDROID_RELEASE_STATE_PARENT:-${TMPDIR:-/tmp}}/android-sign.XXXXXXXX")
trap 'rm -rf -- "$state"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir "$state/public"
apk="znet-sink-$version-android-$format.apk"
# Recheck the unsigned input immediately before signing; never re-sign an APK.
python3 scripts/verify-unsigned-android-apk.py "$unsigned" --build-tools "$tools" --expected-abis "$abis" \
  --expected-version "$version" --expected-commit "$commit" --receipt "$state/unsigned.json" > /dev/null
python3 - "$state/unsigned.json" android-host-evidence/unsigned-verification.json <<'PY'
import json, pathlib, sys
actual, built = [json.loads(pathlib.Path(path).read_text()) for path in sys.argv[1:]]
del actual['package']['versionName']
if actual != built:
    sys.exit('Unsigned APK does not match this build verification receipt')
PY
"$tools/zipalign" -p -f 4 "$unsigned" "$state/aligned.apk"
if ! ANDROID_KEYSTORE_PATH="$ANDROID_KEYSTORE_PATH" ANDROID_KEYSTORE_PASSWORD="$ANDROID_KEYSTORE_PASSWORD" \
    ANDROID_KEY_ALIAS="$ANDROID_KEY_ALIAS" ANDROID_KEY_PASSWORD="$ANDROID_KEY_PASSWORD" \
    "$JAVA_HOME/bin/java" --class-path "$tools/lib/apksigner.jar" scripts/AndroidReleaseSigner.java \
    "$state/aligned.apk" "$state/public/$apk" >/dev/null 2>&1; then
  echo 'Android APK signing failed. Check the 0600 keystore, alias and signing passwords.' >&2
  exit 1
fi
unset ANDROID_KEYSTORE_PATH ANDROID_KEYSTORE_PASSWORD ANDROID_KEY_ALIAS ANDROID_KEY_PASSWORD
python3 scripts/verify-release-android-apk.py "$state/public/$apk" --build-tools "$tools" \
  --expected-commit "$commit" --expected-core-commit "$core_commit" --format "$format" --version "$version" \
  --receipt "$state/public/release-verification.json" > /dev/null
node scripts/license-artifact.mjs --apk "$state/public/$apk" --profile release-signed \
  --frontend build/license-inventory.frontend.json --output "$state/license-inventory.actual.json" \
  --receipt "$state/public/license-artifact-receipt.json"
(cd "$state/public" && shasum -a 256 "$apk" > SHA256SUMS)
# Only finished signed bytes and their three public proofs leave private state.
mv "$state/public" "$output"
