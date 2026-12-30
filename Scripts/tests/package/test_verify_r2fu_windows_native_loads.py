#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for isolated *_native.dll load verification."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

SCRIPTS = pathlib.Path(__file__).resolve().parents[2]
WORKSPACE_BUILD_ROOT = SCRIPTS.parent / ".build"
for _dir in (str(SCRIPTS / "package"), str(SCRIPTS / "tests" / "release")):
    if _dir not in sys.path:
        sys.path.insert(0, _dir)

import package_r2fu_windows_zip as packager  # noqa: E402
import verify_r2fu_windows_native_loads as loader  # noqa: E402
from _publish_release_test_helpers import load_module as load_publisher, write_release_artifact  # noqa: E402


def write_zip(path: pathlib.Path, entries: list[tuple[str, bytes]]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries:
            archive.writestr(name, data)


class VerifyR2FUWindowsNativeLoadsTests(unittest.TestCase):
    def test_accepts_passing_isolated_probe_and_ignores_subdirs(self):
        with tempfile.TemporaryDirectory() as directory:
            zip_path = pathlib.Path(directory) / "runtime.zip"
            write_zip(zip_path, [
                ("Ros2ForUnity/Plugins/Windows/x86_64/msg_native.dll", b"pe"),
                ("Ros2ForUnity/Plugins/Windows/x86_64/rcl.dll", b"pe"),
                ("Ros2ForUnity/Plugins/Windows/x86_64/sub/ignored_native.dll", b"pe"),
                ("Ros2ForUnity/Plugins/Windows/x86_64/readme.txt", b"text"),
            ])
            fake_completed = subprocess.CompletedProcess(
                ["python"], 0, json.dumps({"checked": 1, "failed": 0, "failures": []}), ""
            )
            with mock.patch.object(loader.os, "name", "nt"), \
                    mock.patch.object(loader.subprocess, "run", return_value=fake_completed) as run:
                result = loader.verify_native_dll_loads(zip_path)
            self.assertEqual(result, {"checked": 1, "failed": 0, "nativeDllCount": 2})
            env = run.call_args.kwargs["env"]
            self.assertNotIn("ROS_DISTRO", env)
            self.assertEqual(env["PATH"].split(";")[0], run.call_args.kwargs["cwd"])

    def test_rejects_failing_native_dll(self):
        with tempfile.TemporaryDirectory() as directory:
            zip_path = pathlib.Path(directory) / "runtime.zip"
            write_zip(zip_path, [("Ros2ForUnity/Plugins/Windows/x86_64/rosgraph_msgs_clock__rosidl_typesupport_c_native.dll", b"pe")])
            payload = {
                "checked": 1,
                "failed": 1,
                "failures": [{
                    "name": "rosgraph_msgs_clock__rosidl_typesupport_c_native.dll",
                    "errorCode": 127,
                    "errorMessage": "Procedure not found",
                }],
            }
            fake_completed = subprocess.CompletedProcess(["python"], 0, json.dumps(payload), "")
            with mock.patch.object(loader.os, "name", "nt"), \
                    mock.patch.object(loader.subprocess, "run", return_value=fake_completed):
                with self.assertRaisesRegex(RuntimeError, r"(?s)1/1.*rosgraph_msgs_clock.*WinError 127"):
                    loader.verify_native_dll_loads(zip_path)

    def test_rejects_zero_native_dlls_and_duplicate_case_insensitive_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            empty_zip = pathlib.Path(directory) / "empty.zip"
            write_zip(empty_zip, [("Ros2ForUnity/readme.txt", b"hi")])
            with mock.patch.object(loader.os, "name", "nt"):
                with self.assertRaisesRegex(RuntimeError, "No native Windows DLLs found"):
                    loader.verify_native_dll_loads(empty_zip)

            no_target_zip = pathlib.Path(directory) / "notarget.zip"
            write_zip(no_target_zip, [("Ros2ForUnity/Plugins/Windows/x86_64/rcl.dll", b"pe")])
            fake_completed = subprocess.CompletedProcess(
                ["python"], 0, json.dumps({"checked": 0, "failed": 0, "failures": []}), ""
            )
            with mock.patch.object(loader.os, "name", "nt"), \
                    mock.patch.object(loader.subprocess, "run", return_value=fake_completed):
                with self.assertRaisesRegex(RuntimeError, "No \\*_native\\.dll files were loaded"):
                    loader.verify_native_dll_loads(no_target_zip)

            dup_zip = pathlib.Path(directory) / "dup.zip"
            write_zip(dup_zip, [
                ("Ros2ForUnity/Plugins/Windows/x86_64/Foo.dll", b"a"),
                ("Ros2ForUnity/Plugins/Windows/x86_64/foo.dll", b"b"),
            ])
            with mock.patch.object(loader.os, "name", "nt"):
                with self.assertRaisesRegex(RuntimeError, "ZIP path collision|Duplicate native DLL"):
                    loader.verify_native_dll_loads(dup_zip)

    def test_requires_windows_and_handles_probe_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            zip_path = pathlib.Path(directory) / "runtime.zip"
            write_zip(zip_path, [("Ros2ForUnity/Plugins/Windows/x86_64/a_native.dll", b"pe")])
            with mock.patch.object(loader.os, "name", "posix"):
                with self.assertRaisesRegex(RuntimeError, "requires Windows"):
                    loader.verify_native_dll_loads(zip_path)
            with mock.patch.object(loader.os, "name", "nt"), \
                    mock.patch.object(loader.subprocess, "run", side_effect=subprocess.TimeoutExpired(["py"], 5)):
                with self.assertRaisesRegex(RuntimeError, "timed out after 5s"):
                    loader.verify_native_dll_loads(zip_path, timeout_seconds=5)
            with mock.patch.object(loader.os, "name", "nt"), \
                    mock.patch.object(loader.subprocess, "run", return_value=subprocess.CompletedProcess(["py"], 3, "", "boom")):
                with self.assertRaisesRegex(RuntimeError, "exit 3.*boom"):
                    loader.verify_native_dll_loads(zip_path)

    def test_package_asset_blocks_output_when_native_load_check_fails(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as directory:
            root = pathlib.Path(directory)
            asset_dir = root / "Ros2ForUnity"
            (asset_dir / "Plugins" / "Windows" / "x86_64").mkdir(parents=True)
            (asset_dir / "Plugins" / "ros2cs_common.dll").write_bytes(b"common")
            (asset_dir / "Plugins" / "Windows" / "x86_64" / "bad_native.dll").write_bytes(b"bad")
            r2fu_root = root / "r2fu"
            r2fu_root.mkdir()
            for name in packager.LEGAL_FILES:
                (r2fu_root / name).write_text(name, encoding="utf-8")
            output_dir = root / "out"
            with mock.patch.object(packager, "verify_native_dll_loads", side_effect=RuntimeError("load failed")):
                with self.assertRaisesRegex(RuntimeError, "load failed"):
                    packager.package_asset(
                        asset_dir=asset_dir,
                        output_dir=output_dir,
                        ros2_for_unity_root=r2fu_root,
                        check_native_loads=True,
                    )
            self.assertEqual(list(output_dir.iterdir()), [])

    def test_publisher_runs_native_load_check_for_windows_lane(self):
        publisher = load_publisher()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            write_release_artifact(
                publisher,
                root,
                ros_distro="jazzy",
                release_tag="v1.2.0",
                ros2cs_sha="a" * 40,
                ros2_for_unity_sha="b" * 40,
            )
            with mock.patch.object(publisher, "verify_native_dll_loads", side_effect=RuntimeError("bad native")) as check:
                with self.assertRaisesRegex(RuntimeError, "bad native"):
                    publisher.validate_release_artifact(root, "jazzy", "v1.2.0")
            check.assert_called_once()


if __name__ == "__main__":
    unittest.main()
