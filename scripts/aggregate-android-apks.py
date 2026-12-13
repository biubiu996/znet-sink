#!/usr/bin/env python3
"""Assemble a checksummed CI summary, never publish or modify built artifacts."""
import argparse
import hashlib
import json
import pathlib
import re
import sys

from android_release import FORMATS, MANIFEST, checksum_text, release_assets


def digest(path):
    sha256 = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def aggregate(source, output, kind, selection, commit, core_commit, version=None):
    if kind not in ("debug", "unsigned", "release") or selection not in (*FORMATS, "all"):
        raise ValueError("Unknown Android APK kind or format selection")
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (commit, core_commit)):
        raise ValueError("App and Zero Core commits must be full lowercase Git SHAs")
    formats = list(FORMATS) if selection == "all" else [selection]
    checksums = "SHA256SUMS"
    release = kind == "release"
    if release:
        if selection != "all":
            raise ValueError("Signed Android release aggregation requires all four formats")
        apk_names, checksums = release_assets(version)
    else:
        if version is not None:
            raise ValueError("--version is only used for signed Android releases")
        apk_names = {fmt: f"znet-sink-android-{fmt}-{kind}.apk" for fmt in formats}
    artifact_names = {fmt: f"android-{kind}-apk-{fmt}" for fmt in formats}
    entries = {entry.name for entry in source.iterdir()}
    if entries != set(artifact_names.values()):
        missing, unexpected = set(artifact_names.values()) - entries, entries - set(artifact_names.values())
        raise ValueError(f"APK format artifacts mismatch: missing={sorted(missing)}, unexpected={sorted(unexpected)}")
    results = []
    certificates = set()
    for fmt, artifact in artifact_names.items():
        directory = source / artifact
        name = apk_names[fmt]
        apk = directory / name
        if sorted(directory.glob("*.apk")) != [apk]:
            raise ValueError(f"Expected exactly one APK for format {fmt}")
        sha256 = digest(apk)
        checksum = (directory / "SHA256SUMS").read_text()
        if checksum != f"{sha256}  {name}\n":
            raise ValueError(f"APK SHA256SUMS mismatch for format {fmt}")
        receipt = json.loads((directory / f"{kind}-verification.json").read_text())
        licenses = json.loads((directory / "license-artifact-receipt.json").read_text())
        debug = kind == "debug"
        abi_triples = {target["abi"]: target["triple"] for target in FORMATS[fmt]}
        expected_abis = set(abi_triples)
        native = receipt.get("nativeByAbi", {})
        package = receipt.get("package", {})
        if (receipt.get("schemaVersion") != f"znet.{kind}-android-apk.v1"
                or receipt.get("buildType") != ("debug" if debug else "release")
                or receipt.get("debuggable") is not debug
                or (kind != "unsigned" and receipt.get("signature", {}).get("verified") is not True)
                or (kind == "unsigned" and receipt.get("unsigned") is not True)
                or receipt.get("zipIntegrity") != "all-entry-crc-verified"
                or receipt.get("nativeVpnRuntimePackaged") is not True
                or receipt.get("commit") != commit
                or receipt.get("apk") != name or receipt.get("sha256") != sha256
                or receipt.get("bytes") != apk.stat().st_size
                or sorted(receipt.get("abis", [])) != sorted(expected_abis)
                or sorted(package.get("abis", [])) != sorted(expected_abis)
                or set(native) != expected_abis
                or any(native[abi].get("targetTriple") != triple for abi, triple in abi_triples.items())):
            raise ValueError(f"APK verification receipt mismatch for format {fmt}")
        if release:
            signature = receipt["signature"]
            certificate = signature.get("certificateSha256", "")
            if (receipt.get("version") != version or receipt.get("format") != fmt or receipt.get("zeroCoreCommit") != core_commit
                    or package.get("versionName") != version or package.get("applicationId") != "org.zerodenet.znetsink"
                    or not re.fullmatch(r"[a-f0-9]{64}", certificate)
                    or signature.get("signerCount") != 1 or signature.get("minimumSdkVerified") != 24
                    or not all(any(name.startswith(f"{scheme} scheme ") and verified is True
                                   for name, verified in signature.get("schemes", {}).items()) for scheme in ("v2", "v3"))):
                raise ValueError(f"Signed release identity or certificate receipt mismatch for format {fmt}")
            certificates.add(certificate)
        license_kind = {"debug": "actual-debug-android-package-license-receipt",
                        "unsigned": "actual-unsigned-android-package-receipt",
                        "release": "actual-release-android-package-license-receipt"}[kind]
        payloads = {item["name"]: item["sha256"] for item in licenses.get("nativePayloads", [])}
        verified_libraries = {f"lib/{abi}/{library}": native[abi].get(field, "") for abi in abi_triples
                              for library, field in (("libgui_lib.so", "nativeLibrarySha256"),
                                                     ("libznet_mobile_runtime.so", "vpnRuntimeLibrarySha256"))}
        if (licenses.get("schemaVersion") != 1 or licenses.get("kind") != license_kind
                or licenses.get("artifact") != {"name": name, "sha256": sha256}
                or any(not re.fullmatch(r"[0-9a-f]{64}", value) or payloads.get(path) != value
                       for path, value in verified_libraries.items())):
            raise ValueError(f"License receipt mismatch for format {fmt}")
        results.append({"format": fmt, "abis": list(abi_triples), "rustTargets": list(abi_triples.values()),
                        "artifact": artifact, "apk": name, "bytes": receipt["bytes"], "sha256": sha256})
    if release and len(certificates) != 1:
        raise ValueError("All Android release APKs must have the same signing certificate")
    # Keep failed aggregations from emitting partial success evidence.
    output.mkdir(parents=True, exist_ok=False)
    (output / checksums).write_text(checksum_text(results))
    (output / MANIFEST).write_text(json.dumps({
        "schemaVersion": "znet.android-apk-manifest.v1", "kind": kind, "commit": commit,
        "zeroCoreCommit": core_commit, "apks": results,
        **({"version": version, "certificateSha256": certificates.pop()} if release else {}),
    }, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=pathlib.Path, required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--kind", choices=("debug", "unsigned", "release"), required=True)
    parser.add_argument("--selection", choices=("all", *FORMATS), default="all")
    parser.add_argument("--version")
    parser.add_argument("--commit", required=True)
    parser.add_argument("--core-commit", required=True)
    args = parser.parse_args()
    try:
        aggregate(args.source, args.output, args.kind, args.selection, args.commit, args.core_commit, args.version)
    except (ValueError, OSError, TypeError, AttributeError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
