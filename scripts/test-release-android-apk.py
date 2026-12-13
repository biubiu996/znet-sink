#!/usr/bin/env python3
"""Offline real aapt/zipalign/keytool/apksigner tests on synthetic APK payloads."""
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from android_release import FORMATS, MANIFEST, verify_draft_assets, release_assets

SCRIPTS = pathlib.Path(__file__).resolve().parent
ROOT = SCRIPTS.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


F = load("test-debug-android-apk.py")
V = load("verify-release-android-apk.py")
AGG = load("aggregate-android-apks.py")
VERSION = "0.0.3-rc.202612091200"
COMMIT, CORE = "1" * 40, "2" * 40
NAMES, CHECKSUMS = release_assets(VERSION)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*args, env=None):
    result = subprocess.run(args, env=env, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{pathlib.Path(args[0]).name} failed (exit {result.returncode}); tool output withheld")
    return result.stdout


def manifest(version, debug):
    p = F.VERIFIER
    permissions = ("INTERNET", "ACCESS_NETWORK_STATE", "RECEIVE_BOOT_COMPLETED", "REQUEST_INSTALL_PACKAGES",
                   "FOREGROUND_SERVICE", "FOREGROUND_SERVICE_SPECIAL_USE")
    permission_xml = "".join(f'<uses-permission android:name="android.permission.{name}"/>' for name in permissions)
    jobs = "".join(f'<service android:name="{name}" android:exported="true" android:permission="android.permission.BIND_JOB_SERVICE"/>'
                   for name in p.JOB_SERVICES)
    receivers = ""
    for name in p.UPDATE_RECEIVERS:
        action = '<intent-filter><action android:name="android.intent.action.MY_PACKAGE_REPLACED"/></intent-filter>' if name.endswith("ReplacedReceiver") else ""
        receivers += f'<receiver android:name="{name}" android:exported="false">{action}</receiver>'
    return f'''<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{p.TAURI_IDENTIFIER}"
        android:versionCode="100" android:versionName="{version}">
      <uses-sdk android:minSdkVersion="24" android:targetSdkVersion="36"/>
      {permission_xml}
      <application android:label="APK Fixture" android:debuggable="{str(debug).lower()}">
        <activity android:name="{p.ACTIVITY}" android:exported="true">
          <intent-filter><action android:name="android.intent.action.MAIN"/><category android:name="android.intent.category.LAUNCHER"/></intent-filter>
        </activity>
        <service android:name="{p.VPN_SERVICE}" android:exported="false" android:permission="android.permission.BIND_VPN_SERVICE"
            android:foregroundServiceType="specialUse">
          <intent-filter><action android:name="android.net.VpnService"/></intent-filter>
          <property android:name="android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE" android:value="vpn_tunnel"/>
        </service>
        {jobs}{receivers}
      </application>
    </manifest>'''


class SignedReleaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sdk = pathlib.Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or pathlib.Path.home() / "Library/Android/sdk")
        cls.tools = sdk / "build-tools/35.0.0"
        cls.android_jar = sdk / "platforms/android-36/android.jar"
        cls.java = pathlib.Path(os.environ["JAVA_HOME"]) / "bin/java" if "JAVA_HOME" in os.environ else shutil.which("java")
        cls.keytool = pathlib.Path(os.environ["JAVA_HOME"]) / "bin/keytool" if "JAVA_HOME" in os.environ else shutil.which("keytool")
        if not cls.android_jar.is_file() or not all((cls.tools / name).is_file() for name in ("aapt", "zipalign", "apksigner", "lib/apksigner.jar")):
            raise RuntimeError("Android SDK 36 and build-tools 35.0.0 are required for real APK signing tests")
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.work = pathlib.Path(temp.name)
        cls.env = {**os.environ, "ANDROID_KEY_ALIAS": "fixture-only"}
        # Generate a throwaway random password (never written into arguments or logs).
        from secrets import token_hex
        cls.env["ANDROID_KEYSTORE_PASSWORD"] = cls.env["ANDROID_KEY_PASSWORD"] = token_hex(24)
        cls.env.pop("ANDROID_KEYSTORE_BASE64", None)
        cls.official = cls.make_key("fixture-a", "ZNet Test Release")
        cls.second = cls.make_key("fixture-b", "Second Test Release")
        cls.debug = cls.make_key("fixture-debug", "Android Debug")
        cls.frontend = cls.work / "frontend.json"
        cls.frontend.write_text('{"fixture":true}')

    @classmethod
    def make_key(cls, name, cn):
        # keytool only makes disposable fixtures. The production signer never
        # passes alias, store path or password as OS process arguments.
        path = cls.work / f"{name}.p12"
        run(cls.keytool, "-genkeypair", "-keystore", path, "-storetype", "PKCS12", "-alias", "fixture-only",
            "-storepass:env", "ANDROID_KEYSTORE_PASSWORD", "-keypass:env", "ANDROID_KEY_PASSWORD",
            "-dname", f"CN={cn}, O=Android Fixture, C=US", "-keyalg", "RSA", "-keysize", "2048",
            "-validity", "2", "-noprompt", env=cls.env)
        path.chmod(0o600)
        return path

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=self.work)
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)

    def input_apk(self, fmt, version=VERSION, debug=False, omit=None):
        xml = self.root / "AndroidManifest.xml"
        xml.write_text(manifest(version, debug))
        apk = self.root / "input.apk"
        apk.unlink(missing_ok=True)
        run(self.tools / "aapt", "package", "-f", "-M", xml, "-I", self.android_jar, "-F", apk)
        specs = FORMATS[fmt]
        triples = [target["triple"] for target in specs]
        materials = ["frontend-package-materials.json", "rust-package-materials.json", "android-package-materials.json", "authoritative-materials.json"]
        inputs = [{"label": f"resources/licenses/{name}", "sha256": sha(ROOT / "resources/licenses" / name)} for name in materials]
        inputs.append({"label": "frontend-inventory", "sha256": sha(self.frontend)})
        target = {"platform": "android", "triple": triples[0], "profile": "release", "features": []}
        if fmt == "universal":
            target.update(triple="universal", triples=triples)
            inputs.extend({"label": f"cargo-inventory:{triple}", "sha256": "a" * 64} for triple in triples)
        with zipfile.ZipFile(apk, "a") as archive:
            archive.writestr("classes.dex", F.dex())
            archive.writestr("assets/tauri.conf.json", json.dumps({"identifier": F.VERIFIER.TAURI_IDENTIFIER, "build": {"devUrl": None}}))
            archive.writestr("assets/license-inventory.native.json", json.dumps({"schemaVersion": 1, "target": target,
                "provenance": {"kind": "android-packaged-license-inventory", "inputs": inputs}, "entries": [], "texts": [], "gaps": []}))
            for spec in specs:
                abi = spec["abi"]
                if abi == omit:
                    continue
                archive.writestr(f"lib/{abi}/libgui_lib.so", F.native(abi))
                archive.writestr(f"lib/{abi}/libznet_mobile_runtime.so", F.native(abi, F.VERIFIER.VPN_RUNTIME_JNI_ENTRY_POINTS))
        return apk

    def sign(self, source, output, store=None):
        aligned = self.root / "aligned.apk"
        run(self.tools / "zipalign", "-p", "-f", "4", source, aligned)
        env = {**self.env, "ANDROID_KEYSTORE_PATH": str(store or self.official)}
        run(self.java, "--class-path", self.tools / "lib/apksigner.jar", SCRIPTS / "AndroidReleaseSigner.java", aligned, output, env=env)

    def verify(self, apk, fmt, version=VERSION):
        return V.verify_release(apk, self.tools, version, fmt, COMMIT, CORE)

    def bundle(self, mismatch=False):
        source = self.root / "artifacts"
        for fmt, name in NAMES.items():
            folder = source / f"android-release-apk-{fmt}"
            folder.mkdir(parents=True)
            unsigned = self.input_apk(fmt)
            abis = [target["abi"] for target in FORMATS[fmt]]
            self.assertTrue(V.UNSIGNED.verify_unsigned(unsigned, self.tools, abis, COMMIT, VERSION)["unsigned"])
            apk = folder / name
            self.sign(unsigned, apk, self.second if mismatch and fmt == "universal" else self.official)
            run(sys.executable, SCRIPTS / "verify-release-android-apk.py", apk, "--build-tools", self.tools,
                "--version", VERSION, "--format", fmt, "--expected-commit", COMMIT, "--expected-core-commit", CORE,
                "--receipt", folder / "release-verification.json")
            run("node", SCRIPTS / "license-artifact.mjs", "--apk", apk, "--profile", "release-signed", "--frontend", self.frontend,
                "--output", self.root / "license-inventory.json", "--receipt", folder / "license-artifact-receipt.json")
            (folder / "SHA256SUMS").write_text(f"{sha(apk)}  {name}\n")
        return source

    def test_real_signed_matrix_aggregation_and_draft_promotion_gate(self):
        source = self.bundle()
        output = self.root / "summary"
        run(sys.executable, SCRIPTS / "aggregate-android-apks.py", "--kind", "release", "--version", VERSION,
            "--source", source, "--output", output, "--commit", COMMIT, "--core-commit", CORE)
        metadata = output / MANIFEST
        catalog = json.loads(metadata.read_bytes())
        self.assertEqual([item["apk"] for item in catalog["apks"]], list(NAMES.values()))
        self.assertRegex(catalog["certificateSha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(catalog["zeroCoreCommit"], CORE)
        draft = {"databaseId": 1, "tagName": "v" + VERSION, "isPrerelease": True, "isDraft": True}
        published_assets = [*source.glob("*/*.apk"), output / CHECKSUMS, metadata]
        assets = [{"name": p.name, "state": "uploaded", "size": p.stat().st_size, "digest": "sha256:" + sha(p)} for p in published_assets]
        verify_draft_assets(draft, [assets], metadata.read_bytes(), sha(metadata), VERSION, COMMIT)
        for missing in range(len(assets)):
            with self.assertRaisesRegex(ValueError, "asset names"):
                verify_draft_assets(draft, [assets[:missing] + assets[missing+1:]], metadata.read_bytes(), sha(metadata), VERSION, COMMIT)
        for invalid in ({"digest": "sha256:" + "0" * 64}, {"state": "starter"}, {"size": 1}):
            with self.assertRaisesRegex(ValueError, "asset bytes"):
                verify_draft_assets(draft, [[{**assets[0], **invalid}, *assets[1:]]], metadata.read_bytes(), sha(metadata), VERSION, COMMIT)
        with self.assertRaisesRegex(ValueError, "asset names"):
            verify_draft_assets(draft, [[*assets, {**assets[0], "name": f"znet-sink-{VERSION}-android-arm64-v8a-unsigned.apk"}]], metadata.read_bytes(), sha(metadata), VERSION, COMMIT)
        for invalid in ({"isDraft": False}, {"isPrerelease": False}, {"tagName": "v0.0.3"}):
            with self.assertRaisesRegex(ValueError, "draft release and channel"):
                verify_draft_assets({**draft, **invalid}, [assets], metadata.read_bytes(), sha(metadata), VERSION, COMMIT)
        with self.assertRaisesRegex(ValueError, "does not match the verified aggregation"):
            verify_draft_assets(draft, [assets], metadata.read_bytes(), "0" * 64, VERSION, COMMIT)
        for fmt in NAMES:
            path = source / f"android-release-apk-{fmt}"
            moved = path.rename(self.root / "missing")
            with self.assertRaisesRegex(ValueError, "format artifacts mismatch"):
                AGG.aggregate(source, self.root / "rejected", "release", "all", COMMIT, CORE, VERSION)
            moved.rename(path)
        self.assertFalse((self.root / "rejected").exists())

    def test_workflow_promotion_dry_run_never_edits_incomplete_draft(self):
        # Run the actual workflow shell block against a local gh stub. This
        # exercises the command ordering and exit gate without network access.
        yaml = (ROOT / ".github/workflows/release.yml").read_text()
        block = re.search(r"^      - name: Publish completed release\n[\s\S]+?^        run: \|\n((?:^          .*\n|\n)+)", yaml, re.M)
        self.assertIsNotNone(block)
        script = "\n".join(line[10:] for line in block[1].splitlines())
        fake = self.root / "gh"
        fake.write_text('''#!/usr/bin/env bash
set -euo pipefail
case "$1 $2" in
  "release view") cat draft-fixture.json ;;
  "release download") cp manifest-fixture.json android-apk-manifest.json ;;
  "api --paginate") cat assets-fixture.json ;;
  "release edit") printf '%s\\n' "$@" > edit-called ;;
  *) exit 91 ;;
esac
''')
        fake.chmod(0o755)
        (self.root / "scripts").symlink_to(SCRIPTS, target_is_directory=True)
        (self.root / "draft-fixture.json").write_text(json.dumps({"databaseId": 1, "tagName": "v" + VERSION,
                                                               "isDraft": True, "isPrerelease": True}))
        items = [{"format": fmt, "apk": name, "bytes": 5, "sha256": "a" * 64,
                  "abis": [target["abi"] for target in FORMATS[fmt]]} for fmt, name in NAMES.items()]
        manifest_path = self.root / "manifest-fixture.json"
        manifest_path.write_text(json.dumps({"schemaVersion": "znet.android-apk-manifest.v1", "kind": "release",
                                             "version": VERSION, "commit": COMMIT, "zeroCoreCommit": CORE,
                                             "certificateSha256": "b" * 64, "apks": items}))
        manifest_sha = sha(manifest_path)
        checksum = AGG.checksum_text(items).encode("ascii")
        assets = [{"name": p["apk"], "size": p["bytes"], "digest": "sha256:" + p["sha256"], "state": "uploaded"} for p in items]
        assets += [{"name": CHECKSUMS, "size": len(checksum), "digest": "sha256:" + hashlib.sha256(checksum).hexdigest(), "state": "uploaded"},
                   {"name": MANIFEST, "size": manifest_path.stat().st_size, "digest": "sha256:" + manifest_sha, "state": "uploaded"}]
        env = {**os.environ, "PATH": str(self.root) + os.pathsep + os.environ["PATH"], "GITHUB_REF_NAME": "v" + VERSION,
               "GITHUB_REPOSITORY": "fixture/project", "GITHUB_SHA": COMMIT, "ANDROID_MANIFEST_SHA256": manifest_sha}
        env.pop("GH_TOKEN", None)
        env.pop("GITHUB_TOKEN", None)
        marker = self.root / "edit-called"
        for entries in (assets[:-2] + assets[-1:], [{**assets[0], "digest": "sha256:" + "0" * 64}, *assets[1:]], assets):
            (self.root / "assets-fixture.json").write_text(json.dumps([entries]))
            result = subprocess.run(["bash", "-c", script], cwd=self.root, env=env, capture_output=True)
            if entries is assets:
                self.assertEqual(result.returncode, 0)
                self.assertIn("--latest=false", marker.read_text().splitlines())
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(marker.exists(), "Draft promotion must not run after a failed gate")

    def test_mixed_real_signing_certificates_block_aggregation(self):
        source = self.bundle(mismatch=True)
        output = self.root / "summary"
        with self.assertRaisesRegex(ValueError, "same signing certificate"):
            AGG.aggregate(source, output, "release", "all", COMMIT, CORE, VERSION)
        self.assertFalse(output.exists())

    def test_release_wrapper_signs_preverified_unsigned_input_and_cleans_private_stage(self):
        project = self.root / "app"
        shutil.copytree(SCRIPTS, project / "scripts")
        (project / "src-tauri").mkdir()
        (project / "package.json").write_text(json.dumps({"version": VERSION}))
        (project / "src-tauri/Cargo.toml").write_text(f'[package]\nversion = "{VERSION}"\n')
        (project / "src-tauri/tauri.conf.json").write_text(json.dumps({"version": VERSION, "bundle": {
            "windows": {"wix": {"version": "0.0.3.100"}}, "macOS": {"bundleVersion": "100"}}}))
        (project / "src-tauri/Info.plist").write_text("<key>CFBundleShortVersionString</key><string>0.0.3</string>"
                                                    "<key>CFBundleVersion</key><string>100</string>")
        (project / "resources").mkdir()
        (project / "resources/licenses").symlink_to(ROOT / "resources/licenses", target_is_directory=True)
        evidence = project / "android-host-evidence"
        evidence.mkdir()
        (project / "build").mkdir()
        shutil.copyfile(self.frontend, project / "build/license-inventory.frontend.json")
        fmt = "arm64-v8a"
        unsigned = evidence / f"znet-sink-android-{fmt}-unsigned.apk"
        shutil.copyfile(self.input_apk(fmt), unsigned)
        prior = V.UNSIGNED.verify_unsigned(unsigned, self.tools, fmt, COMMIT)
        V.PACKAGE.write_receipt(evidence / "unsigned-verification.json", prior)
        fake_git = self.root / "git"
        fake_git.write_text(f'''#!/usr/bin/env bash
case "$*" in
  'rev-list --count HEAD') echo 100 ;;
  'rev-parse HEAD') echo {COMMIT} ;;
  '-C ../core rev-parse HEAD') echo {CORE} ;;
  *) exit 91 ;;
esac
''')
        fake_git.chmod(0o755)
        private = self.root / "private"
        private.mkdir(mode=0o700)
        env = {**self.env, "PATH": str(self.root) + os.pathsep + os.environ["PATH"],
               "ANDROID_HOME": str(self.tools.parent.parent), "JAVA_HOME": str(pathlib.Path(self.java).resolve().parent.parent),
               "ANDROID_KEYSTORE_PATH": str(self.official), "ANDROID_RELEASE_STATE_PARENT": str(private),
               "GITHUB_REF_NAME": "v" + VERSION, "ZERO_CORE_COMMIT": CORE, "ZNET_ANDROID_TARGET": "aarch64"}
        run("bash", project / "scripts/build-android-release.sh", "sign", "--version", VERSION, env=env)
        self.assertEqual(list(private.iterdir()), [])
        public = project / "android-release-evidence"
        apk = public / NAMES[fmt]
        self.assertEqual({p.name for p in public.iterdir()}, {apk.name, "SHA256SUMS", "release-verification.json", "license-artifact-receipt.json"})
        self.assertEqual(self.verify(apk, fmt)["sha256"], sha(apk))
        self.assertEqual(json.loads((public / "license-artifact-receipt.json").read_text())["artifact"]["sha256"], sha(apk))
        self.assertEqual(sha(unsigned), prior["sha256"])

        shutil.rmtree(public)
        env["ANDROID_KEYSTORE_PATH"] = str(private / "missing-key")
        failure = subprocess.run(["bash", project / "scripts/build-android-release.sh", "sign", "--version", VERSION],
                                 cwd=project, env=env, capture_output=True)
        self.assertNotEqual(failure.returncode, 0)
        self.assertIn(b"APK signing failed", failure.stderr)
        self.assertNotIn(os.fsencode(env["ANDROID_KEYSTORE_PATH"]), failure.stdout + failure.stderr)
        self.assertNotIn(env["ANDROID_KEYSTORE_PASSWORD"].encode(), failure.stdout + failure.stderr)
        self.assertFalse(public.exists())
        self.assertEqual(list(private.iterdir()), [])

    def test_rejects_unsigned_debuggable_debug_certificate_wrong_name_missing_abi_and_wrong_version(self):
        fmt = "universal"
        apk = self.root / NAMES[fmt]
        shutil.copyfile(self.input_apk(fmt), apk)
        with self.assertRaisesRegex(ValueError, "tool rejected"):
            self.verify(apk, fmt)
        cases = [("debuggable", {"debug": True}, self.official), ("Debug certificate", {}, self.debug),
                 ("versionName", {"version": "0.0.4"}, self.official)]
        cases.extend(("Incomplete", {"omit": spec["abi"]}, self.official) for spec in FORMATS[fmt])
        for reason, options, store in cases:
            with self.subTest(reason=reason, options=options):
                self.sign(self.input_apk(fmt, **options), apk, store)
                before = sha(apk)
                with self.assertRaisesRegex(ValueError, reason):
                    self.verify(apk, fmt)
                self.assertEqual(sha(apk), before)
        self.sign(self.input_apk(fmt), apk)
        for suffix in ("-unsigned", "-debug"):
            renamed = apk.with_stem(apk.stem + suffix)
            shutil.copyfile(apk, renamed)
            with self.assertRaisesRegex(ValueError, "filename"):
                self.verify(renamed, fmt)
        before = sha(apk)
        self.assertEqual(self.verify(apk, fmt)["sha256"], before)
        self.assertEqual(sha(apk), before)


if __name__ == "__main__":
    unittest.main()
