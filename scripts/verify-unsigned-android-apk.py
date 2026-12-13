#!/usr/bin/env python3
"""Inspect a build-owned APK without executing or signing it.

Uses existing aapt to inspect packaged job/installer declarations. This is
package evidence, never a claim of OS execution or installation acceptance.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import struct
import sys
import zipfile

SPEC = importlib.util.spec_from_file_location("android_package_verifier", pathlib.Path(__file__).with_name("verify-debug-android-apk.py"))
PACKAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKAGE)


def resolve_build_tools(directory=None):
    if directory is not None:
        return pathlib.Path(directory)
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if sdk:
        for version in ("35.0.0", "36.0.0"):
            tools = pathlib.Path(sdk) / "build-tools" / version
            if (tools / "aapt").is_file():
                return tools
    aapt = shutil.which("aapt")
    if aapt:
        return pathlib.Path(aapt).parent
    raise ValueError("Existing Android aapt is required; pass --build-tools or set ANDROID_HOME")


def require_unsigned(apk):
    with zipfile.ZipFile(apk) as archive:
        names = archive.namelist()
        signatures = [name for name in names if name.upper().startswith("META-INF/")
                      and name.upper().endswith((".RSA", ".DSA", ".EC", ".SF"))]
        if signatures:
            raise ValueError("APK contains a v1 signature entry")
    with apk.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(max(0, size - 65557))
        tail = handle.read()
        eocd = tail.rfind(b"PK\x05\x06")
        if eocd < 0 or eocd + 22 > len(tail):
            raise ValueError("missing ZIP end record")
        comment_length = struct.unpack_from("<H", tail, eocd + 20)[0]
        if eocd + 22 + comment_length != len(tail):
            raise ValueError("invalid ZIP end record")
        central_offset = struct.unpack_from("<I", tail, eocd + 16)[0]
        if central_offset == 0xFFFFFFFF:
            raise ValueError("ZIP64 APK is outside this verification contract")
        if central_offset < 24 or central_offset > size:
            raise ValueError("invalid APK central directory")
        handle.seek(central_offset - 16)
        if handle.read(16) == b"APK Sig Block 42":
            raise ValueError("APK contains a v2/v3 signing block")
    if apk.with_suffix(apk.suffix + ".idsig").exists():
        raise ValueError("APK has an adjacent v4 signature sidecar")


def release_manifest(apk, tools, expected_abi, version=None):
    manifest = PACKAGE.run_tool([tools / "aapt", "dump", "xmltree", apk, "AndroidManifest.xml"])
    platform_manifest = PACKAGE.verify_platform_manifest(manifest, PACKAGE.TAURI_IDENTIFIER)
    application = next(node for node in PACKAGE.manifest_nodes(manifest)["children"] if node["tag"] == "application")
    PACKAGE.manifest_boolean(application, "android:debuggable", False, required=False)
    badging = PACKAGE.run_tool([tools / "aapt", "dump", "badging", apk])
    package = PACKAGE.verify_badging(badging, expected_abi, PACKAGE.TAURI_IDENTIFIER)
    if version is not None:
        package_line = next(line for line in badging.splitlines() if line.startswith("package: name="))
        if re.findall(r"\bversionName='([^']*)'", package_line) != [version]:
            raise ValueError("Packaged versionName does not match the expected release version")
        package["versionName"] = version
    return {"platformManifest": platform_manifest, "package": package,
            "manifestXmltreeSha256": hashlib.sha256(manifest.encode()).hexdigest()}


def verify_unsigned(apk: pathlib.Path, build_tools=None, expected_abi="arm64-v8a", expected_commit=None, expected_version=None) -> dict:
    if expected_commit is not None and not re.fullmatch(r"[0-9a-f]{40}", expected_commit):
        raise ValueError("Expected commit must be a full lowercase Git SHA")
    before = PACKAGE.identity(apk)
    apk_sha = PACKAGE.digest(apk)
    contents = PACKAGE.verify_contents(apk, expected_abi)
    require_unsigned(apk)
    manifest = release_manifest(apk, resolve_build_tools(build_tools), expected_abi, expected_version)
    if PACKAGE.identity(apk) != before or PACKAGE.digest(apk) != apk_sha:
        raise ValueError("APK changed during verification")
    return {"schemaVersion": "znet.unsigned-android-apk.v1", "buildType": "release",
            "apk": apk.name, "bytes": before[2], "sha256": apk_sha, "unsigned": True, "debuggable": False,
            **({"commit": expected_commit} if expected_commit is not None else {}),
            **manifest, **contents}


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("apk", type=pathlib.Path)
        parser.add_argument("--build-tools", type=pathlib.Path)
        parser.add_argument("--expected-commit")
        parser.add_argument("--expected-version")
        parser.add_argument("--receipt", type=pathlib.Path)
        PACKAGE.add_abi_argument(parser)
        arguments = parser.parse_args()
        if arguments.receipt is not None and arguments.receipt.resolve() == arguments.apk.resolve():
            raise ValueError("Receipt cannot overwrite the APK")
        result = verify_unsigned(arguments.apk, arguments.build_tools, arguments.expected_abi, arguments.expected_commit, arguments.expected_version)
        if arguments.receipt is not None:
            PACKAGE.write_receipt(arguments.receipt, result)
        print(json.dumps(result))
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
