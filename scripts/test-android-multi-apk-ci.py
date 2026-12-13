#!/usr/bin/env python3
"""Registry, real NDK wrapper, workflow (PyYAML), and aggregation contracts."""
import hashlib
import importlib.util
import json
import os
import pathlib
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
SPEC = importlib.util.spec_from_file_location("aggregate_android_apks", SCRIPTS / "aggregate-android-apks.py")
AGG = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AGG)
REGISTRY = json.loads((SCRIPTS / "android-build-targets.json").read_text())
FORMATS = ("arm64-v8a", "armeabi-v7a", "x86_64", "universal")
TRIPLES = ("aarch64-linux-android", "armv7-linux-androideabi", "x86_64-linux-android")
MATRIX = [
    {"target": target, "format": fmt, "rust_targets": triple}
    for target, fmt, triple in zip(("aarch64", "armv7", "x86_64", "universal"), FORMATS, (*TRIPLES, ",".join(TRIPLES)))
]
COMMIT, CORE_COMMIT = "1" * 40, "2" * 40


def node(*args, check=True):
    return subprocess.run(["node", "scripts/android-build-target.mjs", *args], cwd=ROOT, capture_output=True,
                          text=True, check=check)


def ndk_for(test):
    ndk = pathlib.Path(os.environ.get("ANDROID_NDK_HOME") or
                       pathlib.Path.home() / "Library/Android/sdk/ndk" / REGISTRY["ndkVersion"])
    if not ndk.exists() and "ANDROID_NDK_HOME" not in os.environ:
        test.skipTest("Pinned local NDK absent; set ANDROID_NDK_HOME to run the compiler probe")
    return ndk


class TargetTests(unittest.TestCase):
    def test_single_target_legacy_stdout_and_metadata(self):
        for name, triple, abi, arch, elf in (
            ("aarch64", TRIPLES[0], FORMATS[0], "arm64", (2, 183, 64)),
            ("armv7", TRIPLES[1], FORMATS[1], "arm", (1, 40, 52)),
            ("x86_64", TRIPLES[2], FORMATS[2], "x86_64", (2, 62, 64)),
            ("i686", "i686-linux-android", "x86", "x86", (1, 3, 52)),
        ):
            with self.subTest(name=name):
                self.assertEqual(node(name).stdout.strip(), f"{triple} {abi} {arch}")
                entry = json.loads(node("--format", name, "debug").stdout)["targets"][0]
                self.assertEqual((entry["elfClass"], entry["elfMachine"], entry["elfHeaderBytes"]), elf)
        self.assertEqual(node().stdout, node("aarch64").stdout)

    def test_universal_matrix_and_individual_format_planning(self):
        for profile in ("debug", "release"):
            universal = json.loads(node("--format", "universal", profile).stdout)
            self.assertEqual([entry["triple"] for entry in universal["targets"]], list(TRIPLES))
            self.assertEqual([entry["abi"] for entry in universal["targets"]], list(FORMATS[:3]))
            self.assertEqual(json.loads(node("--matrix", "all", profile).stdout)["include"], MATRIX)
            for row in MATRIX:
                self.assertEqual(json.loads(node("--matrix", row["format"], profile).stdout)["include"], [row])
        self.assertEqual(node("universal").stdout, "".join(node(name).stdout for name in ("aarch64", "armv7", "x86_64")))

    def test_invalid_names_and_i686_release_fail_at_entry_point(self):
        for args in (("bogus",), ("__proto__",), ("--format", "universal", "staging"),
                     ("--build-rows", "i686", "release"), ("--matrix", "x86", "release"), ("--matrix", "invalid", "debug")):
            self.assertNotEqual(node(*args, check=False).returncode, 0)
        result = subprocess.run(["bash", "scripts/build-android-unsigned.sh"], cwd=ROOT, capture_output=True,
                                text=True, env={**os.environ, "ZNET_ANDROID_TARGET": "i686"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported Android inventory target/profile", result.stderr)

    def test_external_bindgen_is_pinned_only_for_targets_that_need_it(self):
        for name in ("armv7", "x86_64", "i686", "universal"):
            self.assertEqual(node("--bindgen-version", name, "debug").stdout.strip(), "0.72.1")
        self.assertEqual(node("--bindgen-version", "aarch64", "release").stdout, "")

    def test_pinned_ndk_wrappers_export_and_compile_every_elf_header(self):
        ndk = ndk_for(self)
        with tempfile.TemporaryDirectory() as temp:
            for name, target in REGISTRY["targets"].items():
                with self.subTest(target=name):
                    binary = pathlib.Path(temp) / f"{name}.so"
                    command = r'''
                        set -euo pipefail
                        source scripts/android-plugin-toolchain.sh
                        key=${1//-/_}
                        upper=$(printf '%s' "$key" | tr '[:lower:]' '[:upper:]')
                        cc=CC_$key; cxx=CXX_$key; ar=AR_$key; linker=CARGO_TARGET_${upper}_LINKER
                        bindgen=BINDGEN_EXTRA_CLANG_ARGS_$key
                        cmake=CMAKE_TOOLCHAIN_FILE_$key
                        test "${!cc##*/}" = "$2-clang"
                        test "${!cxx##*/}" = "$2-clang++"
                        test "${!ar##*/}" = llvm-ar
                        test "${!linker}" = "${!cc}"
                        [[ "${!bindgen}" = "--target=$2 --sysroot="*'/sysroot"' ]]
                        test -f "${!cmake}"
                        test "$ANDROID_NDK_ROOT" = "$ANDROID_NDK_HOME"
                        "${!cc}" --version
                        "${!cxx}" --version > /dev/null
                        "${!ar}" --version > /dev/null
                        printf 'int znet_probe(void){return 0;}\n' | "${!cc}" -x c - -shared -o "$3"
                    '''
                    run = subprocess.run(["bash", "-c", command, "probe", target["triple"],
                                          target["ndkTriple"] + "24", binary], cwd=ROOT, capture_output=True,
                                         env={**os.environ, "ANDROID_NDK_HOME": str(ndk)})
                    self.assertEqual(run.returncode, 0, "NDK export/version/compile probe failed")
                    self.assertIn(b"clang version", run.stdout)
                    header = binary.read_bytes()
                    self.assertEqual(header[:6], b"\x7fELF" + bytes((target["elfClass"], 1)))
                    self.assertEqual(struct.unpack_from("<HH", header, 16), (3, target["elfMachine"]))
                    self.assertEqual(struct.unpack_from("<H", header, 52 if target["elfClass"] == 2 else 40)[0], target["elfHeaderBytes"])
        self.assertEqual(REGISTRY["targets"]["armv7"]["ndkTriple"], "armv7a-linux-androideabi")

    def test_cmake_native_dependencies_resolve_the_exact_abi_and_minimum_api(self):
        ndk = ndk_for(self)
        cmake = shutil.which("cmake")
        if not cmake:
            self.skipTest("CMake absent; required for non-ARM64 AWS-LC builds")
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / "CMakeLists.txt").write_text('''
cmake_minimum_required(VERSION 3.19)
project(znet_probe C)
file(WRITE "${CMAKE_BINARY_DIR}/selection" "${ANDROID_ABI}|${ANDROID_PLATFORM}")
add_library(probe SHARED probe.c)
''')
            (root / "probe.c").write_text('''
#if __ANDROID_API__ != 24
#error Bad Android API
#endif
int znet_probe(void) { return __ANDROID_API__; }
''')
            for name, target in REGISTRY["targets"].items():
                with self.subTest(name=name):
                    output = root / name
                    env = {**os.environ, "TARGET": target["triple"], "ANDROID_NDK_HOME": str(ndk)}
                    configured = subprocess.run([cmake, "-S", root, "-B", output,
                                                 f"-DCMAKE_TOOLCHAIN_FILE={SCRIPTS / 'android-ndk-toolchain.cmake'}"],
                                                cwd=ROOT, capture_output=True, env=env)
                    self.assertEqual(configured.returncode, 0, "NDK CMake configure failed")
                    self.assertEqual((output / "selection").read_text(), f"{target['abi']}|android-24")
                    built = subprocess.run([cmake, "--build", output], cwd=ROOT, capture_output=True, env=env)
                    self.assertEqual(built.returncode, 0, "NDK CMake build failed")
                    header = (output / "libprobe.so").read_bytes()[:64]
                    self.assertEqual(header[4], target["elfClass"])
                    self.assertEqual(struct.unpack_from("<H", header, 18)[0], target["elfMachine"])


class WorkflowTests(unittest.TestCase):
    def test_manual_workflows_derive_matrix_and_pin_inputs(self):
        for kind, profile in (("debug", "debug"), ("unsigned", "release")):
            with self.subTest(kind=kind):
                workflow = yaml.load((ROOT / f".github/workflows/android-{kind}-host.yml").read_text(), Loader=yaml.BaseLoader)
                self.assertEqual(workflow["permissions"], {"contents": "read"})
                self.assertEqual(set(workflow["on"]), {"pull_request", "push", "workflow_dispatch"})
                inputs = workflow["on"]["workflow_dispatch"]["inputs"]
                self.assertEqual(inputs["zero_core_ref"]["default"], "feat/android-mobile-core")
                self.assertEqual(inputs["apk_formats"]["type"], "choice")
                self.assertEqual(inputs["apk_formats"]["default"], "all")
                self.assertEqual(inputs["apk_formats"]["options"], ["all", *FORMATS])
                jobs = workflow["jobs"]
                self.assertEqual(set(jobs), {"plan-android-apks", "build-android-apk", "aggregate-android-apks"})
                self.assertTrue(all(job["if"] == "github.event_name == 'workflow_dispatch'" for job in jobs.values()))
                plan, build, aggregate = (jobs[key] for key in ("plan-android-apks", "build-android-apk", "aggregate-android-apks"))
                self.assertIn(f'--matrix "$APK_FORMATS" {profile}', next(s["run"] for s in plan["steps"] if s.get("id") == "plan"))
                self.assertEqual(build["needs"], "plan-android-apks")
                self.assertIn("fromJSON(needs.plan-android-apks.outputs.matrix)", build["strategy"]["matrix"])
                self.assertEqual(build["strategy"]["fail-fast"], "false")
                core = next(s["with"] for s in build["steps"] if s.get("with", {}).get("path") == "core")
                self.assertIn("needs.plan-android-apks.outputs.core_commit", core["ref"])
                self.assertIn("matrix.rust_targets", next(s["with"]["targets"] for s in build["steps"] if s.get("uses", "").startswith("dtolnay/")))
                sdk = next(s["run"] for s in build["steps"] if "sdkmanager" in s.get("run", ""))
                self.assertIn("--ndk-version", sdk)
                self.assertIn("'platforms;android-36' 'build-tools;35.0.0'", sdk)
                self.assertIn("--bindgen-version", sdk)
                self.assertIn('cargo install --locked --version "$bindgen_version" bindgen-cli', sdk)
                self.assertEqual(node("--ndk-version").stdout.strip(), "27.3.13750724")
                commands = [step.get("run", "") for step in build["steps"]]
                self.assertIn(f"bash scripts/build-android-{kind}.sh", commands)
                upload = next(s for s in build["steps"] if s.get("uses", "").startswith("actions/upload-artifact"))
                self.assertEqual(upload["with"]["name"], f"android-{kind}-apk-${{{{ matrix.format }}}}")
                self.assertEqual(upload["if"], "success()")
                cleanup = next(s for s in build["steps"] if "rm -rf" in s.get("run", ""))
                self.assertEqual(cleanup["if"], "always()")
                self.assertLess(build["steps"].index(cleanup), build["steps"].index(upload))
                self.assertIn("$RUNNER_TEMP/android-apk-private", cleanup["run"])
                self.assertEqual(set(aggregate["needs"]), {"plan-android-apks", "build-android-apk"})
                download = next(s for s in aggregate["steps"] if s.get("uses", "").startswith("actions/download-artifact"))
                summary = next(s for s in aggregate["steps"] if s.get("uses", "").startswith("actions/upload-artifact"))
                self.assertEqual(download["with"]["pattern"], f"android-{kind}-apk-*")
                self.assertEqual(download["with"]["merge-multiple"], "false")
                self.assertFalse(summary["with"]["name"].startswith(f"android-{kind}-apk-"), "retry must not re-download summary")
                self.assertTrue(any("aggregate-android-apks.py" in s.get("run", "") for s in aggregate["steps"]))

    def test_shared_build_retains_license_gradle_and_ephemeral_signer_gates(self):
        shared = (SCRIPTS / "build-android-apk.sh").read_text()
        for gate in ("pnpm test:licenses", "license-rust.mjs", "ZNET_REQUIRE_LICENSE_INVENTORY=1", "install-license-android-hook.mjs",
                     "license-artifact.mjs", "testUniversal${variant}UnitTest", "test${variant}UnitTest", 'trap \'rm -rf -- "$state"\' EXIT',
                     'ANDROID_USER_HOME="$state/android-user"', 'test ! -e "$ANDROID_USER_HOME/debug.keystore"',
                     "signature']['certificateSha256", 'verify-$kind-android-apk.py', 'SHA256SUMS'):
            self.assertIn(gate, shared)


class BuildDryRunTests(unittest.TestCase):
    def test_runtime_staging_exact_tauri_targets_and_private_state_cleanup(self):
        # Exercise the real shell helpers and target registry. Fake tool calls
        # stop just before Android APK assembly; the pinned NDK probe is separate.
        for kind, selection, names, abis in (
            ("debug", "universal", ("aarch64", "armv7", "x86_64"), FORMATS[:3]),
            ("unsigned", "armv7", ("armv7",), (FORMATS[1],)),
            ("debug", "i686", ("i686",), ("x86",)),
        ):
            with self.subTest(kind=kind, selection=selection), tempfile.TemporaryDirectory() as temp:
                base = pathlib.Path(temp)
                project = base / "app"
                scripts = project / "scripts"
                scripts.mkdir(parents=True)
                for name in (f"build-android-{kind}.sh", "build-android-apk.sh", "android-build-target.mjs",
                             "android-build-targets.json", "android-plugin-toolchain.sh", "android-ndk-toolchain.cmake"):
                    shutil.copyfile(SCRIPTS / name, scripts / name)
                for name in ("license-rust.mjs", "install-license-android-hook.mjs", f"test-{kind}-android-apk.py"):
                    (scripts / name).touch()
                (base / "core").mkdir()
                (base / "core/Cargo.toml").touch()
                sdk, ndk, jdk = (base / name for name in ("sdk", "ndk", "jdk"))
                (sdk / "platforms/android-36").mkdir(parents=True)
                ndk.mkdir()
                (ndk / "source.properties").write_text(f"Pkg.Revision = {REGISTRY['ndkVersion']}\n")
                host = {"Darwin": "darwin-x86_64", "Linux": "linux-x86_64"}[platform.system()]
                bin_dir = ndk / f"toolchains/llvm/prebuilt/{host}/bin"
                home = base / "home"
                cargo_bin = home / ".cargo/bin"

                def executable(path, body="exit 0"):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{body}\n")
                    path.chmod(0o755)

                for path in (jdk / "bin/java", jdk / "bin/javac", jdk / "bin/keytool",
                             sdk / "build-tools/35.0.0/apksigner", sdk / "build-tools/35.0.0/aapt", bin_dir / "llvm-ar"):
                    executable(path)
                for target in REGISTRY["targets"].values():
                    for compiler in ("clang", "clang++"):
                        executable(bin_dir / f"{target['ndkTriple']}24-{compiler}")
                executable(cargo_bin / "bindgen", f"echo 'bindgen {REGISTRY['bindgenCliVersion']}'")
                executable(cargo_bin / "cargo", '''
if [[ $1 == fetch ]]; then exit 0; fi
while [[ $1 != --target ]]; do shift; done
triple=$2
mkdir -p "$CARGO_TARGET_DIR/$triple/release"
printf '%s' "$triple" > "$CARGO_TARGET_DIR/$triple/release/libznet_mobile_runtime.so"
''')
                executable(cargo_bin / "pnpm", '''
if [[ $1 != tauri ]]; then exit 0; fi
printf '%s\\n' "$@" > tauri-args
printf '%s\\n' "$ORG_GRADLE_PROJECT_abiList" "$ORG_GRADLE_PROJECT_archList" "$ORG_GRADLE_PROJECT_targetList" > gradle-props
touch "$ANDROID_USER_HOME/debug.keystore"
exit 23
''')
                private = base / "private"
                private.mkdir()
                jni = project / "src-tauri/gen/android/app/src/main/jniLibs"
                stale = jni / "stale"
                stale.mkdir(parents=True)
                (stale / "libznet_mobile_runtime.so").touch()
                (stale / "unrelated.so").touch()
                env = {**os.environ, "HOME": str(home), "ANDROID_HOME": str(sdk), "ANDROID_NDK_HOME": str(ndk),
                       "JAVA_HOME": str(jdk), "ZNET_DEBUG_STATE_PARENT": str(private), "CARGO_TARGET_DIR": str(base / "out"),
                       "ZNET_ANDROID_DEBUG_TARGET": selection, "ZNET_ANDROID_TARGET": selection}
                run = subprocess.run(["bash", scripts / f"build-android-{kind}.sh"], env=env, cwd=project, capture_output=True)
                self.assertEqual(run.returncode, 23, "dry-run must stop at Tauri, not earlier")
                self.assertFalse(list(private.iterdir()), "private Android state must be removed on failure")
                self.assertFalse((stale / "libznet_mobile_runtime.so").exists())
                self.assertTrue((stale / "unrelated.so").exists())
                args = (project / "tauri-args").read_text().splitlines()
                self.assertEqual(args[args.index("--target") + 1:args.index("--ci")], list(names))
                self.assertEqual("--debug" in args, kind == "debug")
                self.assertIn("--apk", args)
                specs = [REGISTRY["targets"][name] for name in names]
                self.assertEqual((project / "gradle-props").read_text().splitlines(),
                                 [",".join(abis), ",".join(spec["gradleArch"] for spec in specs), ",".join(names)])
                for abi, spec in zip(abis, specs):
                    self.assertEqual((jni / abi / "libznet_mobile_runtime.so").read_text(), spec["triple"])


class AggregationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.source = self.root / "artifacts"
        self.source.mkdir()
        self.output = self.root / "summary"

    def populate(self, kind="debug", formats=FORMATS):
        for fmt in formats:
            artifact = self.source / f"android-{kind}-apk-{fmt}"
            artifact.mkdir()
            apk = artifact / f"znet-sink-android-{fmt}-{kind}.apk"
            apk.write_bytes(f"{kind}:{fmt}:synthetic apk".encode())
            sha = hashlib.sha256(apk.read_bytes()).hexdigest()
            (artifact / "SHA256SUMS").write_text(f"{sha}  {apk.name}\n")
            targets = AGG.FORMATS[fmt]
            abis = [target["abi"] for target in targets]
            debug = kind == "debug"
            receipt = {"schemaVersion": f"znet.{kind}-android-apk.v1", "buildType": "debug" if debug else "release",
                       "debuggable": debug, "signature": {"verified": debug}, "unsigned": not debug,
                       "zipIntegrity": "all-entry-crc-verified", "nativeVpnRuntimePackaged": True,
                       "commit": COMMIT, "apk": apk.name, "bytes": apk.stat().st_size, "sha256": sha,
                       "abis": abis, "package": {"abis": abis},
                       "nativeByAbi": {t["abi"]: {"targetTriple": t["triple"], "nativeLibrarySha256": "a" * 64,
                                                   "vpnRuntimeLibrarySha256": "b" * 64} for t in targets}}
            (artifact / f"{kind}-verification.json").write_text(json.dumps(receipt))
            license_kind = "actual-debug-android-package-license-receipt" if debug else "actual-unsigned-android-package-receipt"
            (artifact / "license-artifact-receipt.json").write_text(json.dumps({
                "schemaVersion": 1, "kind": license_kind, "artifact": {"name": apk.name, "sha256": sha},
                "nativePayloads": [{"name": f"lib/{abi}/{lib}", "sha256": char * 64}
                                   for abi in abis for lib, char in (("libgui_lib.so", "a"), ("libznet_mobile_runtime.so", "b"))],
            }))

    def aggregate(self, kind="debug", selection="all"):
        AGG.aggregate(self.source, self.output, kind, selection, COMMIT, CORE_COMMIT)

    def test_full_summary_cli_produces_all_formats_and_consolidated_checksums(self):
        self.populate()
        subprocess.run([sys.executable, AGG.__file__, "--source", self.source, "--output", self.output,
                        "--kind", "debug", "--selection", "all", "--commit", COMMIT, "--core-commit", CORE_COMMIT], check=True)
        manifest = json.loads((self.output / "android-apk-manifest.json").read_text())
        self.assertEqual(manifest["commit"], COMMIT)
        self.assertEqual(manifest["zeroCoreCommit"], CORE_COMMIT)
        self.assertEqual([apk["format"] for apk in manifest["apks"]], list(FORMATS))
        self.assertEqual(manifest["apks"][-1]["abis"], list(FORMATS[:3]))
        self.assertEqual((self.output / "SHA256SUMS").read_text(), "".join(
            (self.source / f"android-debug-apk-{fmt}" / "SHA256SUMS").read_text() for fmt in FORMATS))

    def test_single_unsigned_format(self):
        self.populate(kind="unsigned", formats=(FORMATS[1],))
        self.aggregate(kind="unsigned", selection=FORMATS[1])
        manifest = json.loads((self.output / "android-apk-manifest.json").read_text())
        self.assertEqual([item["rustTargets"] for item in manifest["apks"]], [[TRIPLES[1]]])

    def test_missing_or_unexpected_format_blocks_aggregation(self):
        self.populate(formats=FORMATS[:-1])
        with self.assertRaisesRegex(ValueError, "missing=.*universal"):
            self.aggregate()
        with self.assertRaisesRegex(ValueError, "unexpected="):
            self.aggregate(selection=FORMATS[0])
        self.assertFalse(self.output.exists())

    def test_checksum_mismatch_blocks_aggregation(self):
        self.populate()
        next((self.source / "android-debug-apk-universal").glob("*.apk")).write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "SHA256SUMS mismatch"):
            self.aggregate()
        self.assertFalse(self.output.exists())

    def test_missing_or_invalid_verifier_and_license_receipts_block_aggregation(self):
        self.populate()
        artifact = self.source / "android-debug-apk-universal"
        path = artifact / "debug-verification.json"
        previous = json.loads(path.read_text())
        for invalid in ({"sha256": "0" * 64}, {"signature": {"verified": False}}, {"abis": list(FORMATS[:2])},
                        {"commit": CORE_COMMIT}):
            path.write_text(json.dumps({**previous, **invalid}))
            with self.assertRaisesRegex(ValueError, "verification receipt mismatch"):
                self.aggregate()
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.aggregate()
        path.write_text(json.dumps(previous))
        license_receipt = artifact / "license-artifact-receipt.json"
        stale_license = json.loads(license_receipt.read_text())
        stale_license["nativePayloads"][0]["sha256"] = "0" * 64
        license_receipt.write_text(json.dumps(stale_license))
        with self.assertRaisesRegex(ValueError, "License receipt mismatch"):
            self.aggregate()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
