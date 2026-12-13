"""Public Android release asset naming and draft promotion checks."""
import argparse
import hashlib
import json
import pathlib
import re
import sys

REGISTRY = json.loads(pathlib.Path(__file__).with_name("android-build-targets.json").read_text())
UNIVERSAL = [REGISTRY["targets"][name] for name in REGISTRY["universal"]]
FORMATS = {**{target["abi"]: [target] for target in UNIVERSAL}, "universal": UNIVERSAL}
MANIFEST = "android-apk-manifest.json"


def require_version(version):
    if not version or not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:rc|dev)\.[0-9]{12})?", version):
        raise ValueError("Expected a managed Android release version without the v prefix")
    return version


def release_assets(version):
    prefix = f"znet-sink-{require_version(version)}-android-"
    return {fmt: f"{prefix}{fmt}.apk" for fmt in FORMATS}, f"{prefix}SHA256SUMS.txt"


def checksum_text(items):
    return "".join(f"{item['sha256']}  {item['apk']}\n" for item in items)


def assert_draft(release, version):
    if (release.get("tagName") != f"v{require_version(version)}" or release.get("isDraft") is not True
            or release.get("isPrerelease") is not ("-" in version)):
        raise ValueError("Expected the matching draft release and channel; refusing to mutate it")
    if type(release.get("databaseId")) is not int or release["databaseId"] <= 0:
        raise ValueError("Draft release database ID is missing")
    return release["databaseId"]


def verify_draft_assets(release, pages, body, expected_sha, version, commit):
    assert_draft(release, version)
    apk_names, checksums = release_assets(version)
    if hashlib.sha256(body).hexdigest() != expected_sha:
        raise ValueError("Android metadata does not match the verified aggregation")
    manifest = json.loads(body)
    if (manifest.get("schemaVersion") != "znet.android-apk-manifest.v1" or manifest.get("kind") != "release"
            or manifest.get("version") != version or manifest.get("commit") != commit
            or not re.fullmatch(r"[a-f0-9]{40}", manifest.get("zeroCoreCommit", ""))
            or not re.fullmatch(r"[a-f0-9]{64}", manifest.get("certificateSha256", ""))):
        raise ValueError("Android metadata has invalid source, version or certificate")
    items = manifest.get("apks", [])
    if [item.get("format") for item in items] != list(apk_names):
        raise ValueError("Android metadata is missing required formats")
    expected = {}
    for item, (fmt, name) in zip(items, apk_names.items()):
        if (item.get("apk") != name or not re.fullmatch(r"[a-f0-9]{64}", item.get("sha256", ""))
                or type(item.get("bytes")) is not int or item["bytes"] <= 0
                or item.get("abis") != [target["abi"] for target in FORMATS[fmt]]):
            raise ValueError(f"Invalid Android metadata for {fmt}")
        expected[name] = (item["bytes"], item["sha256"])
    checksum_bytes = checksum_text(items).encode("ascii")
    expected[checksums] = (len(checksum_bytes), hashlib.sha256(checksum_bytes).hexdigest())
    expected[MANIFEST] = (len(body), expected_sha)
    android_assets = [asset for page in pages for asset in page if asset["name"] == MANIFEST or
                      (asset["name"].startswith("znet-sink-") and "-android-" in asset["name"])]
    if sorted(asset["name"] for asset in android_assets) != sorted(expected):
        raise ValueError("Draft Android asset names do not match the required signed release set")
    for asset in android_assets:
        size, digest = expected[asset["name"]]
        if asset.get("state") != "uploaded" or asset.get("size") != size or asset.get("digest") != f"sha256:{digest}":
            raise ValueError(f"Draft Android asset bytes do not match verified aggregation: {asset['name']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("draft-id", "check-draft-assets"):
        cmd = sub.add_parser(command)
        cmd.add_argument("--version", required=True)
        cmd.add_argument("--draft", required=True, type=pathlib.Path)
        if command == "check-draft-assets":
            cmd.add_argument("--assets", required=True, type=pathlib.Path)
            cmd.add_argument("--manifest", required=True, type=pathlib.Path)
            cmd.add_argument("--manifest-sha256", required=True)
            cmd.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        release = json.loads(args.draft.read_text())
        if args.command == "draft-id":
            print(assert_draft(release, args.version))
        else:
            verify_draft_assets(release, json.loads(args.assets.read_text()), args.manifest.read_bytes(),
                                args.manifest_sha256, args.version, args.commit)
    except (ValueError, OSError, TypeError, AttributeError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
