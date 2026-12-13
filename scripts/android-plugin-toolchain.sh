#!/usr/bin/env bash
# Source before Cargo/Tauri so bindgen reads the real NDK headers.
znet_android_toolchain() {
  : "${ANDROID_NDK_HOME:?Android NDK required}"
  local host bin script script_dir registry version rows triple wrapper key linker
  case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) host=linux-x86_64 ;;
    Darwin-*) host=darwin-x86_64 ;;
    *) echo 'Unsupported NDK build host' >&2; return 1 ;;
  esac
  bin="$ANDROID_NDK_HOME/toolchains/llvm/prebuilt/$host/bin"
  if [[ -n ${ZSH_VERSION:-} ]]; then
    script=${(%):-%x}
  else
    script=${BASH_SOURCE[0]}
  fi
  script_dir=$(cd "$(dirname "$script")" && pwd) || return 1
  registry="$script_dir/android-build-target.mjs"
  version=$(node "$registry" --ndk-version) || return 1
  if ! awk -F '=[[:space:]]*' -v version="$version" '
    /^Pkg.Revision[[:space:]]*=/ {sub(/[[:space:]]+$/, "", $2); if ($2 == version) found=1}
    END {exit !found}
  ' "$ANDROID_NDK_HOME/source.properties"; then
    echo "Android NDK $version is required" >&2
    return 1
  fi
  rows=$(node "$registry" --ndk-rows) || return 1
  test -x "$bin/llvm-ar" || return 1
  while read -r triple wrapper; do
    if ! test -x "$bin/$wrapper-clang" || ! test -x "$bin/$wrapper-clang++"; then
      echo "Missing Android API-specific Clang wrapper: $wrapper" >&2
      return 1
    fi
    key=${triple//-/_}
    linker=$(printf '%s' "$key" | tr '[:lower:]' '[:upper:]')
    export "CC_$key=$bin/$wrapper-clang" "CXX_$key=$bin/$wrapper-clang++" "AR_$key=$bin/llvm-ar"
    export "CARGO_TARGET_${linker}_LINKER=$bin/$wrapper-clang"
    # Bindgen runs as a host executable, not through the target Clang wrapper.
    export "BINDGEN_EXTRA_CLANG_ARGS_$key=--target=$wrapper --sysroot=\"$bin/../sysroot\""
    export "CMAKE_TOOLCHAIN_FILE_$key=$script_dir/android-ndk-toolchain.cmake"
  done <<< "$rows"
  export ANDROID_NDK_ROOT="$ANDROID_NDK_HOME"
  export PATH="$bin:$PATH"
}
znet_android_toolchain
