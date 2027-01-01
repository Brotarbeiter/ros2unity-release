#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for typesupport kit validation in the R2FU release publisher."""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock
import uuid
import zipfile

if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _publish_release_test_helpers import (  # noqa: E402
    load_module,
    typesupport_kit,
    write_all_artifacts,
    write_passing_verification_ledger,
    write_release_artifact,
    write_typesupport_kit,
)


class PublishR2FUWindowsReleaseKitTests(unittest.TestCase):
    release_tag = "v1.2.0"
    ros2cs_sha = "a" * 40
    ros2_for_unity_sha = "b" * 40

    def setUp(self) -> None:
        import verify_r2fu_windows_native_loads
        patcher = mock.patch.object(
            verify_r2fu_windows_native_loads, "verify_native_dll_loads", return_value={"checked": 1, "failed": 0}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_all(self, module, artifact_root: pathlib.Path) -> None:
        write_all_artifacts(
            module,
            artifact_root,
            release_tag=self.release_tag,
            ros2cs_sha=self.ros2cs_sha,
            ros2_for_unity_sha=self.ros2_for_unity_sha,
        )

    def jazzy_kit_paths(self, module, artifact_root: pathlib.Path):
        return module.kit_artifact_paths(artifact_root, "jazzy")

    def test_rejects_missing_kit_files(self):
        module = load_module()
        for index in range(3):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as directory:
                artifact_root = pathlib.Path(directory)
                self.write_all(module, artifact_root)
                missing = self.jazzy_kit_paths(module, artifact_root)[index]
                missing.unlink()
                with self.assertRaisesRegex(RuntimeError, "Typesupport kit is missing required file"):
                    module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_kit_from_another_build(self):
        module = load_module()
        cases = (
            ("runtimeZip", {"runtime_sha256": "0" * 64}, "runtimeZip SHA256 does not match"),
            ("ros2cs", {"ros2cs_sha": "c" * 40}, "ros2cs commit does not match"),
            ("ros2_for_unity", {"ros2_for_unity_sha": "d" * 40}, "ros2-for-unity commit does not match"),
            ("releaseTag", {"release_tag": "v1.1.0"}, "does not identify release tag"),
        )
        for label, overrides, pattern in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                artifact_root = pathlib.Path(directory)
                self.write_all(module, artifact_root)
                runtime_zip = artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
                params = {
                    "ros_distro": "jazzy",
                    "release_tag": self.release_tag,
                    "ros2cs_sha": self.ros2cs_sha,
                    "ros2_for_unity_sha": self.ros2_for_unity_sha,
                    "runtime_zip_name": runtime_zip.name,
                    "runtime_sha256": hashlib.sha256(runtime_zip.read_bytes()).hexdigest(),
                }
                params.update(overrides)
                write_typesupport_kit(artifact_root, **params)
                with self.assertRaisesRegex(RuntimeError, pattern):
                    module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_changed_kit_archive_or_sidecar(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all(module, artifact_root)
            zip_path, _, _ = self.jazzy_kit_paths(module, artifact_root)
            with zipfile.ZipFile(zip_path) as source:
                entries = [(info.filename, source.read(info.filename)) for info in source.infolist()]
            with zipfile.ZipFile(zip_path, "w") as target:
                for name, data in entries:
                    if name == "share/rosidl_generator_cs/resource/msg.cs.em":
                        data = b"tampered"
                    target.writestr(name, data)
            with self.assertRaisesRegex(RuntimeError, "SHA256 sidecar mismatch"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_repacked_kit_with_divergent_dll(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all(module, artifact_root)
            runtime_zip = artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
            write_typesupport_kit(
                artifact_root,
                ros_distro="jazzy",
                release_tag=self.release_tag,
                ros2cs_sha=self.ros2cs_sha,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
                runtime_zip_name=runtime_zip.name,
                runtime_sha256=hashlib.sha256(runtime_zip.read_bytes()).hexdigest(),
                extra_files={"lib/dotnet/std_msgs_assembly.dll": b"different-build"},
            )
            with self.assertRaisesRegex(RuntimeError, "DLL copies differ"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_outer_manifest_mismatch_with_inner_manifest(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all(module, artifact_root)
            _, _, manifest_path = self.jazzy_kit_paths(module, artifact_root)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["toolchain"]["dotnetSdk"] = "9.0.100"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "does not match embedded"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_mismatched_common_mvid_and_missing_toolchain(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all(module, artifact_root)
            zip_path, sha_path, manifest_path = self.jazzy_kit_paths(module, artifact_root)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            with zipfile.ZipFile(zip_path) as source:
                entries = [(info.filename, source.read(info.filename)) for info in source.infolist()]
            inner = json.loads(dict(entries)[typesupport_kit.MANIFEST_NAME])
            inner["ros2csCommon"]["mvid"] = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            with zipfile.ZipFile(zip_path, "w") as target:
                for name, data in entries:
                    if name == typesupport_kit.MANIFEST_NAME:
                        data = (json.dumps(inner, indent=2) + "\n").encode("utf-8")
                    target.writestr(name, data)
            digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
            sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
            manifest["ros2csCommon"]["mvid"] = inner["ros2csCommon"]["mvid"]
            manifest["sha256"] = digest
            manifest["sizeBytes"] = zip_path.stat().st_size
            manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "mvid does not match"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all(module, artifact_root)
            runtime_zip = artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
            write_typesupport_kit(
                artifact_root,
                ros_distro="jazzy",
                release_tag=self.release_tag,
                ros2cs_sha=self.ros2cs_sha,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
                runtime_zip_name=runtime_zip.name,
                runtime_sha256=hashlib.sha256(runtime_zip.read_bytes()).hexdigest(),
                toolchain={"cl": "cl.exe", "ros2Root": "C:\\ros2_jazzy\\ros2-windows"},
            )
            with self.assertRaisesRegex(RuntimeError, "missing 'dotnetSdk'"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_kit_toolchain_mismatch_with_runtime(self):
        module = load_module()
        cases = (
            ("dotnetSdk", {"dotnetSdk": "9.0.100"}, r"toolchain does not match runtime manifest toolchain \(dotnetSdk\)"),
            ("ros2Root", {"ros2Root": "D:\\ros2_jazzy\\ros2-windows"}, r"toolchain does not match runtime manifest toolchain \(ros2Root\)"),
            ("cl", {"cl": "other.exe"}, r"toolchain does not match runtime manifest toolchain \(cl\)"),
        )
        for label, overrides, pattern in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                artifact_root = pathlib.Path(directory)
                self.write_all(module, artifact_root)
                runtime_zip = artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
                toolchain = {"cl": "cl.exe", "dotnetSdk": "11.0.100", "ros2Root": "C:\\ros2_jazzy\\ros2-windows"}
                toolchain.update(overrides)
                write_typesupport_kit(
                    artifact_root,
                    ros_distro="jazzy",
                    release_tag=self.release_tag,
                    ros2cs_sha=self.ros2cs_sha,
                    ros2_for_unity_sha=self.ros2_for_unity_sha,
                    runtime_zip_name=runtime_zip.name,
                    runtime_sha256=hashlib.sha256(runtime_zip.read_bytes()).hexdigest(),
                    toolchain=toolchain,
                )
                with self.assertRaisesRegex(RuntimeError, pattern):
                    module.validate_release_artifacts(artifact_root, self.release_tag)

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all(module, artifact_root)
            manifest_path = artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            del manifest["toolchain"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "missing toolchain"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_accepts_kit_manifest_larger_than_sidecar_limit(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            artifact_root = root / "artifacts"
            self.write_all(module, artifact_root)
            runtime_zip = artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
            extra = {f"include/bulk_msgs/msg/f{i:04d}.hpp": b"x" for i in range(2800)}
            _, _, manifest_path = write_typesupport_kit(
                artifact_root,
                ros_distro="jazzy",
                release_tag=self.release_tag,
                ros2cs_sha=self.ros2cs_sha,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
                runtime_zip_name=runtime_zip.name,
                runtime_sha256=hashlib.sha256(runtime_zip.read_bytes()).hexdigest(),
                extra_files=extra,
            )
            self.assertGreater(manifest_path.stat().st_size, module.MAX_SIDECAR_BYTES)
            write_passing_verification_ledger(artifact_root, release_tag=self.release_tag)
            attestation_path = root / "attestation.json"
            self.assertEqual(module.main([
                "--release-tag", self.release_tag,
                "--artifact-root", str(artifact_root),
                "--expected-test-source-commit", "release:fixture|r2fu:fixture",
                "--write-attestation", str(attestation_path),
            ]), 0)
            digests = json.loads(attestation_path.read_text(encoding="utf-8"))["assets"]
            self.assertEqual(len(digests), 18)


if __name__ == "__main__":
    unittest.main()
