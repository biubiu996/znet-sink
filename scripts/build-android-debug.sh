#!/usr/bin/env bash
# Installable development host only. Never retain a development signing key.
set -euo pipefail
exec bash "$(dirname "$0")/build-android-apk.sh" debug "${ZNET_ANDROID_DEBUG_TARGET:-aarch64}"
