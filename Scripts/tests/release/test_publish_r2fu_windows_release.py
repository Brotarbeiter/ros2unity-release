#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Artifact, metadata, DLL-hash, and licence validation tests for the R2FU release publisher."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _publish_release_test_helpers import (  # noqa: E402
    SCRIPT_PATH,
    load_module,
    replace_archive_entry,
    rewrite_archive,
    write_all_artifacts,
    write_release_artifact,
)

class PublishR2FUWindowsReleaseTests(unittest.TestCase):
    """Verify that publication only accepts gated Humble/Jazzy/Lyrical artifacts."""

    release_tag = "v0.8.0"
    ros2cs_sha = "a" * 40
    ros2_for_unity_sha = "b" * 40

    def setUp(self) -> None:
        # Fake fixture archives contain non-PE bytes; patch the source function before load_module re-imports it.
        import verify_r2fu_windows_native_loads
        patcher = mock.patch.object(
            verify_r2fu_windows_native_loads, "verify_native_dll_loads", return_value={"checked": 1, "failed": 0}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_all_artifacts(self, module, artifact_root: pathlib.Path) -> None:
        for ros_distro in module.REQUIRED_ROS_DISTROS:
            write_release_artifact(
                module,
                artifact_root,
                ros_distro=ros_distro,
                release_tag=self.release_tag,
                ros2cs_sha=self.ros2cs_sha,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
            )

    def test_accepts_three_consistent_gated_artifacts(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)

            artifacts = module.validate_release_artifacts(artifact_root, self.release_tag)

            self.assertEqual([artifact.ros_distro for artifact in artifacts], list(module.REQUIRED_ROS_DISTROS))
            self.assertEqual({artifact.ros2cs_sha for artifact in artifacts}, {self.ros2cs_sha})
            self.assertEqual({artifact.ros2_for_unity_sha for artifact in artifacts}, {self.ros2_for_unity_sha})

    def test_rejects_artifacts_without_release_provenance(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            manifest_path = (
                artifact_root
                / "jazzy"
                / "windows_x86_64"
                / "Ros2ForUnity_jazzy_standalone_windows_x86_64.manifest.json"
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            del manifest["release"]
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "missing release provenance"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_cross_distro_source_mix(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            write_release_artifact(
                module,
                artifact_root,
                ros_distro="lyrical",
                release_tag=self.release_tag,
                ros2cs_sha="c" * 40,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
            )

            with self.assertRaisesRegex(RuntimeError, "different ros2cs source SHAs"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_archive_with_stale_metadata_tag(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            write_release_artifact(
                module,
                artifact_root,
                ros_distro="jazzy",
                release_tag="v0.6.0-jazzy-preview.1-59-gbe0cfe4",
                ros2cs_sha=self.ros2cs_sha,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
            )
            manifest_path = (
                artifact_root
                / "jazzy"
                / "windows_x86_64"
                / "Ros2ForUnity_jazzy_standalone_windows_x86_64.manifest.json"
            )
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["release"]["releaseTag"] = self.release_tag
            manifest["release"]["metadata"]["releaseTag"] = self.release_tag
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "expected release tag 'v0.8.0'"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_archive_with_stale_ros2cs_common_dll(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            output_dir = artifact_root / "jazzy" / "windows_x86_64"
            zip_path = output_dir / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
            replace_archive_entry(
                zip_path,
                "Ros2ForUnity/Plugins/ros2cs_common.dll",
                b"stale-ros2cs-common-assembly",
            )
            digest = module.sha256_file(zip_path)
            (output_dir / "Ros2ForUnity_jazzy_standalone_windows_x86_64.sha256.txt").write_text(
                f"{digest}  {zip_path.name}\n",
                encoding="utf-8",
            )
            manifest_path = output_dir / "Ros2ForUnity_jazzy_standalone_windows_x86_64.manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["sha256"] = digest
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "runtime binary validation failed"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def jazzy_zip(self, artifact_root: pathlib.Path) -> pathlib.Path:
        return artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"

    def test_rejects_archive_without_each_licence_file(self):
        module = load_module()

        for legal_path in module.REQUIRED_LEGAL_FILES:
            with self.subTest(legal_path), tempfile.TemporaryDirectory() as directory:
                artifact_root = pathlib.Path(directory)
                self.write_all_artifacts(module, artifact_root)
                rewrite_archive(self.jazzy_zip(artifact_root),
                                lambda entries: [entry for entry in entries if entry[0] != legal_path])

                with self.assertRaisesRegex(RuntimeError, f"licence validation failed(.|\n)*missing '{legal_path}'"):
                    module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_archive_with_empty_notice(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            rewrite_archive(self.jazzy_zip(artifact_root), lambda entries: [
                (name, b"" if name == "Ros2ForUnity/NOTICE" else contents) for name, contents in entries])

            with self.assertRaisesRegex(RuntimeError, "'Ros2ForUnity/NOTICE' is empty"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_archive_with_duplicate_notice(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            rewrite_archive(self.jazzy_zip(artifact_root),
                            lambda entries: entries + [("Ros2ForUnity/NOTICE", b"stale asset notice")])

            with self.assertRaisesRegex(RuntimeError, "ZIP path collision.*Ros2ForUnity/NOTICE"):
                module.validate_release_artifacts(artifact_root, self.release_tag)

    def test_rejects_inconsistent_directory_spelling(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            rewrite_archive(self.jazzy_zip(artifact_root), lambda entries: entries + [
                ("Ros2ForUnity/Docs/Readme.txt", b"readme"),
                ("Ros2ForUnity/docs/Notes.txt", b"notes"),
            ])
            with self.assertRaisesRegex(RuntimeError, "ZIP path collision"):
                module.validate_release_artifacts(artifact_root, self.release_tag)


    def test_archive_member_limit_is_checked_before_reading_metadata(self):
        module = load_module()
        import r2fu_zip
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            with mock.patch.object(r2fu_zip, "MAX_MEMBER_BYTES", 16):
                with self.assertRaisesRegex(RuntimeError, "ZIP exceeds the decompression limits"):
                    module.validate_release_artifacts(artifact_root, self.release_tag)


    def test_wsl2_release_rejects_missing_streaming_assets_despite_matching_hashes(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            platform = "ubuntu_wsl2_x86_64"
            write_release_artifact(
                module, artifact_root, ros_distro="jazzy", platform=platform,
                release_tag=self.release_tag, ros2cs_sha=self.ros2cs_sha,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
            )
            zip_path, _, _ = module.artifact_paths(artifact_root, "jazzy", platform)
            rewrite_archive(zip_path, lambda entries: [
                (name, data) for name, data in entries if not name.startswith("StreamingAssets/")
            ])

            with self.assertRaisesRegex(RuntimeError, "StreamingAssets resource index"):
                module.validate_release_artifact(artifact_root, "jazzy", self.release_tag, platform=platform)



if __name__ == "__main__":
    unittest.main()
