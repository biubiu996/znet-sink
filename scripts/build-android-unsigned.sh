#!/usr/bin/env bash
# Reviewable Release host only. This does not sign or publish the APK.
set -euo pipefail
exec bash "$(dirname "$0")/build-android-apk.sh" release "${ZNET_ANDROID_TARGET:-aarch64}"
