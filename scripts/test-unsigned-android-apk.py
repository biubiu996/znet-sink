#!/usr/bin/env python3
"""Unsigned APK parser/contract fixtures, not installed-package evidence."""
import importlib.util
import json
import pathlib
import struct
import subprocess
import sys
import unittest


def load(script):
    spec = importlib.util.spec_from_file_location(script, pathlib.Path(__file__).with_name(script))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


F = load("test-debug-android-apk.py")
V = load("verify-unsigned-android-apk.py")


class UnsignedApkTests(F.ApkFixture):
    def fixture(self, abis):
        self.select_abis(abis)
        self.tool_outputs["badging"] = self.tool_outputs["badging"].replace(F.VERIFIER.APP_ID, F.VERIFIER.TAURI_IDENTIFIER)
        self.tool_outputs["manifest"] = F.MANIFEST.replace(F.VERIFIER.APP_ID, F.VERIFIER.TAURI_IDENTIFIER).replace(
            "0x0101000f)=(type 0x12)0xffffffff", "0x0101000f)=(type 0x12)0x0")
        self.write_tools()

    def verify(self, abis):
        return V.verify_unsigned(self.apk, self.tools, abis, F.SHA)

    def test_supported_abi_sets_and_existing_default(self):
        for abis in [*F.FORMATS, ("x86",)]:
            with self.subTest(abis=abis):
                self.fixture(abis)
                receipt = self.verify(abis)
                self.assertTrue(receipt["unsigned"])
                self.assertFalse(receipt["debuggable"])
                self.assertEqual(receipt["abis"], list(abis))
                self.assertEqual(receipt["platformManifest"]["sameProcess"], F.VERIFIER.TAURI_IDENTIFIER)
                for abi in abis:
                    self.assertEqual(receipt["nativeByAbi"][abi]["jniFunctionExports"], list(F.VERIFIER.JNI_ENTRY_POINTS))
        self.fixture(("arm64-v8a",))
        self.assertEqual(V.verify_unsigned(self.apk, self.tools)["abi"], "arm64-v8a")
        calls = [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(calls[-2:], [["aapt", "dump", "xmltree", self.apk.name, "AndroidManifest.xml"],
                                      ["aapt", "dump", "badging", self.apk.name]])

    def test_each_format_rejects_missing_abi_or_library_mismatched_elf_and_strays(self):
        for abis in F.FORMATS:
            abi = abis[-1]
            runtime = f"lib/{abi}/libznet_mobile_runtime.so"
            for case in ("missing-abi", "missing-host", "missing-runtime", "mismatch", "extra", "empty-stray"):
                with self.subTest(abis=abis, case=case):
                    self.fixture(abis)
                    if case == "missing-abi":
                        self.entries = {k: v for k, v in self.entries.items() if not k.startswith(f"lib/{abi}/")}
                    elif case == "missing-host":
                        del self.entries[f"lib/{abi}/libgui_lib.so"]
                    elif case == "missing-runtime":
                        del self.entries[runtime]
                    elif case == "mismatch":
                        other = abis[0] if len(abis) > 1 else "x86"
                        self.entries[runtime] = F.native(other, F.VERIFIER.VPN_RUNTIME_JNI_ENTRY_POINTS)
                    elif case == "extra":
                        self.entries["lib/x86/extra.so"] = F.native("x86")
                    else:
                        self.entries["lib/x86/"] = b""
                    self.write_zip()
                    with self.assertRaises(ValueError):
                        self.verify(abis)

    def test_each_format_rejects_permission_expansion_debug_manifest_and_v1_signature(self):
        for abis in F.FORMATS:
            for case in ("permissions", "debuggable", "signed"):
                with self.subTest(abis=abis, case=case):
                    self.fixture(abis)
                    if case == "permissions":
                        self.tool_outputs["manifest"] = self.tool_outputs["manifest"].replace(
                            "android.permission.CAMERA", "android.permission.READ_CONTACTS")
                    elif case == "debuggable":
                        self.tool_outputs["manifest"] = self.tool_outputs["manifest"].replace(
                            "0x0101000f)=(type 0x12)0x0", "0x0101000f)=(type 0x12)0xffffffff")
                    else:
                        self.entries["META-INF/TEST.RSA"] = b"synthetic signature marker"
                    self.write_tools()
                    self.write_zip()
                    with self.assertRaises(ValueError):
                        self.verify(abis)
                    self.entries.pop("META-INF/TEST.RSA", None)

    def test_rejects_v2_v3_block_and_v4_sidecar(self):
        abis = F.FORMATS[-1]
        self.fixture(abis)
        sidecar = self.apk.with_suffix(".apk.idsig")
        sidecar.write_bytes(b"synthetic sidecar")
        with self.assertRaisesRegex(ValueError, "v4 signature"):
            self.verify(abis)
        sidecar.unlink()
        body = self.apk.read_bytes()
        eocd = body.rfind(b"PK\x05\x06")
        central = struct.unpack_from("<I", body, eocd + 16)[0]
        marker = struct.pack("<QQ", 24, 24) + b"APK Sig Block 42"
        modified = bytearray(body[:central] + marker + body[central:])
        struct.pack_into("<I", modified, eocd + len(marker) + 16, central + len(marker))
        self.apk.write_bytes(modified)
        with self.assertRaisesRegex(ValueError, "v2/v3 signing block"):
            self.verify(abis)

    def test_release_badging_checks_exact_abis_and_sdk_versions(self):
        abis = F.FORMATS[-1]
        self.fixture(abis)
        base = self.tool_outputs["badging"]
        for invalid in (base.replace("'arm64-v8a'", "'x86'"), base.replace("'36'", "'35'"), base.replace("'24'", "'23'")):
            self.tool_outputs["badging"] = invalid
            self.write_tools()
            with self.assertRaises(ValueError):
                self.verify(abis)

    def test_release_cli_both_abi_flags_and_atomic_receipt(self):
        self.fixture(F.MAINSTREAM)
        for flag in ("--expected-abi", "--expected-abis"):
            command = [sys.executable, V.__file__, self.apk, "--build-tools", self.tools,
                       "--expected-commit", F.SHA, "--receipt", self.receipt, flag, ",".join(F.MAINSTREAM)]
            subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(json.loads(self.receipt.read_text())["abis"], F.MAINSTREAM)
            self.receipt.unlink()
        self.entries["META-INF/TEST.SF"] = b"synthetic signature"
        self.write_zip()
        self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
        self.assertFalse(self.receipt.exists())


if __name__ == "__main__":
    unittest.main()
