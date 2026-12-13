#!/usr/bin/env python3
"""Read-only verification of a signed, tag-versioned Android release APK."""
import argparse
import importlib.util
import json
import pathlib
import re
import sys
import zipfile

from android_release import FORMATS, release_assets

SPEC = importlib.util.spec_from_file_location("unsigned_apk_verifier", pathlib.Path(__file__).with_name("verify-unsigned-android-apk.py"))
UNSIGNED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UNSIGNED)
PACKAGE = UNSIGNED.PACKAGE


def verify_release(apk, tools, version, fmt, commit, core_commit):
    names, _ = release_assets(version)
    if apk.name != names[fmt]:
        raise ValueError("APK filename does not match the signed Android release contract")
    if not all(re.fullmatch(r"[a-f0-9]{40}", sha) for sha in (commit, core_commit)):
        raise ValueError("App and Zero Core commits must be full lowercase Git SHAs")
    before = PACKAGE.identity(apk)
    digest = PACKAGE.digest(apk)
    abis = [target["abi"] for target in FORMATS[fmt]]
    signature_output = PACKAGE.run_tool([tools / "apksigner", "verify", "--verbose", "--print-certs", "--min-sdk-version", "24", apk])
    signature = PACKAGE.verify_signature(signature_output)
    subjects = re.findall(r"^Signer #\d+ certificate DN: ([^\r\n]+)$", signature_output, re.M)
    if len(subjects) != 1 or re.search(r"(?:^|[,+;])\s*CN\s*=\s*\"?Android\s+Debug\"?\s*(?:$|[,+;])", subjects[0], re.I):
        raise ValueError("Missing release certificate subject or Android Debug certificate is forbidden")
    for scheme in ("v2", "v3"):
        if sum(value for name, value in signature["schemes"].items() if name.startswith(f"{scheme} scheme ")) != 1:
            raise ValueError("Both APK Signature Schemes v2 and v3 must verify")
    if apk.with_suffix(".apk.idsig").exists():
        raise ValueError("Unexpected APK v4 signature sidecar")
    PACKAGE.run_tool([tools / "zipalign", "-c", "-p", "4", apk])
    contents = PACKAGE.verify_contents(apk, abis)
    manifest = UNSIGNED.release_manifest(apk, tools, abis, version)
    if PACKAGE.identity(apk) != before or PACKAGE.digest(apk) != digest:
        raise ValueError("APK changed during verification")
    return {"schemaVersion": "znet.release-android-apk.v1", "buildType": "release", "debuggable": False,
            "version": version, "format": fmt, "commit": commit, "zeroCoreCommit": core_commit,
            "apk": apk.name, "bytes": before[2], "sha256": digest, "signature": signature, **manifest, **contents}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=pathlib.Path)
    parser.add_argument("--build-tools", required=True, type=pathlib.Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--format", required=True, choices=FORMATS)
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--expected-core-commit", required=True)
    parser.add_argument("--receipt", required=True, type=pathlib.Path)
    args = parser.parse_args()
    try:
        if args.receipt.resolve() == args.apk.resolve():
            raise ValueError("Receipt cannot overwrite the APK")
        result = verify_release(args.apk, args.build_tools, args.version, args.format, args.expected_commit, args.expected_core_commit)
        PACKAGE.write_receipt(args.receipt, result)
        print(json.dumps(result))
    except (ValueError, OSError, zipfile.BadZipFile, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
