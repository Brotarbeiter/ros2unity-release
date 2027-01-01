#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Action WSL2, Zenoh, self-marker, and Player <-> rclpy interop verification."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from unittest import mock

VALIDATE_DIR = pathlib.Path(__file__).resolve().parents[2] / "validate"
if str(VALIDATE_DIR) not in sys.path:
    sys.path.insert(0, str(VALIDATE_DIR))

import _verification_features as vf  # noqa: E402
import _verification_ledger as vl  # noqa: E402
import _verification_wsl_actions as vwa  # noqa: E402
import run_release_verification as rv  # noqa: E402


class ReleaseVerificationActionTests(unittest.TestCase):
    def test_wsl_scripts_guard_set_u_and_relative_hint_paths(self) -> None:
        py_sh = vwa.build_wsl_ros_python_script(
            distro="jazzy", rmw="rmw_cyclonedds_cpp", domain_id=46,
            py_wsl="/mnt/d/ros2unity/rclpy_action.py", args=["server", "/rv_test", "/tmp/r"],
        )
        self.assertIn("set +u\nsource /opt/ros/jazzy/setup.bash\nset -u", py_sh)
        self.assertIn("unset ", py_sh)
        self.assertIn("CYCLONEDDS_URI", py_sh)
        self.assertIn("RMW_IMPLEMENTATION=rmw_cyclonedds_cpp ROS_DOMAIN_ID=46", py_sh)

        with tempfile.TemporaryDirectory() as directory:
            plugins = pathlib.Path(directory)
            (plugins / "ros2cs_core.dll").write_bytes(b"dll")
            csproj = vwa.build_linux_interop_csproj(plugins)
            self.assertIn("<TargetFramework>net8.0</TargetFramework>", csproj)
            self.assertIn("<HintPath>../z/Ros2ForUnity/Plugins/ros2cs_core.dll</HintPath>", csproj)
            self.assertNotIn("\\", csproj)

    def test_unity_actions_self_markers_require_reject_remove_and_timeout(self) -> None:
        for marker in ("RV_ACTION_REJECT_PASS", "RV_ACTION_REMOVE_ACTIVE_PASS", "RV_ACTION_TIMEOUT_PASS"):
            self.assertIn(marker, vwa.EXPECTED_SELF_MARKERS)
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            probe_dir = root / "r2fu" / "tests" / "UnityTestHost" / "Probes" / "ReleaseFeatures"
            probe_dir.mkdir(parents=True)
            for name in (
                "R2FU.ReleaseFeatures.EditMode.asmdef",
                "ReleaseActionWakeEditModeTests.cs",
                "ReleaseActionPlayerProbe.cs",
                "ReleaseActionPlayerProbe.Interop.cs",
                "ReleaseActionPlayerBuilder.cs",
            ):
                (probe_dir / name).write_text("// stub\n", encoding="utf-8")
            attempt_dir = root / "att"
            attempt_dir.mkdir()
            (attempt_dir / "EditMode-Actions.xml").write_text(
                '<test-run total="4" passed="4" failed="0" skipped="0" inconclusive="0">'
                + "".join(
                    f'<test-case fullname="ReleaseActionWakeEditModeTests.{n}" result="Passed" />'
                    for n in vf.EXPECTED_ACTIONS_EDITMODE_TESTS
                )
                + "</test-run>",
                encoding="utf-8",
            )
            (attempt_dir / "EditMode-Actions.log").write_text("RMW: rmw_zenoh_cpp\n", encoding="utf-8")
            fake_router = mock.Mock(pid=4242)
            fake_router.poll.return_value = None

            def fake_run(cmd, log_path, *, cwd, env=None, unset_env=(), timeout_seconds=None):
                if "-rvBuildPath" in cmd:
                    out = pathlib.Path(cmd[cmd.index("-rvBuildPath") + 1])
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(b"exe")
                    return 0
                if pathlib.Path(cmd[0]).name == "Probe.exe":
                    rlog = pathlib.Path(cmd[cmd.index("-logFile") + 1])
                    present = [m for m in vwa.EXPECTED_SELF_MARKERS if m != "RV_ACTION_TIMEOUT_PASS"]
                    rlog.write_text("RMW: rmw_zenoh_cpp\n" + "\n".join(present) + "\n", encoding="utf-8")
                return 0

            item = {"id": "actions-unity-lyrical-win-zenoh", "distro": "lyrical", "rmw": "rmw_zenoh_cpp"}
            with mock.patch.object(vf, "ensure_prepared_host", return_value={"zipSha256": "a" * 64}), \
                    mock.patch.object(vf, "wait_for_idle_toolchain", return_value=None) as mock_wait, \
                    mock.patch.object(vf, "prepare_zenoh_port_override", return_value=({}, "default:7447")), \
                    mock.patch.object(vf, "launch_zenoh_router_with_env", return_value=fake_router), \
                    mock.patch.object(vf, "terminate_process_tree") as mock_term, \
                    mock.patch.object(vf, "run_cmd", side_effect=fake_run), \
                    mock.patch.object(vf.time, "sleep", return_value=None):
                rc, _, meta = vf.run_unity_actions_item(
                    item, r2fu_root=root / "r2fu", zip_path=root / "z.zip", zip_sha256="a" * 64,
                    test_source_commit="c1", unity_editor=root / "Unity.exe",
                    scratch_root=root / "sc", attempt_dir=attempt_dir, attempt_num=1,
                    attempt_log=attempt_dir / "a.log", ros2_windows_root=root / "ros2",
                )
            self.assertEqual(rc, 1)
            self.assertFalse(meta["players"]["mono"]["markers"]["RV_ACTION_TIMEOUT_PASS"])
            self.assertEqual(
                mock_wait.call_args_list,
                [
                    mock.call(),
                    mock.call(ignored_tree_root_pids=(4242,)),
                    mock.call(ignored_tree_root_pids=(4242,)),
                ],
            )
            mock_term.assert_called_once_with(fake_router)

    def test_dispatch_player_rclpy_action_interop_uses_host_editor(self) -> None:
        items = {str(i["id"]): i for i in vl.load_matrix()}
        item = items["actions-player-rclpy-jazzy-linux"]
        args = rv.parse_args([
            "--release-tag", "v1.3.0-rc.2", "--artifact-root", ".", "--r2fu-root", ".",
            "--unity-windows-editor", "u0.exe", "--unity-host-editor", "u6.exe",
        ])
        self.assertEqual(rv._select_editor(item, args), pathlib.Path("u6.exe"))
        self.assertEqual(rv._select_editor(items["actions-player-rclpy-jazzy-windows"], args), pathlib.Path("u6.exe"))
        self.assertIsNone(rv._select_editor(items["actions-rclpy-jazzy-linux"], args))
        self.assertEqual(items["actions-rclpy-jazzy-linux"]["backend"], "net8.0+rclpy")
        with mock.patch.object(rv, "run_player_rclpy_action_interop", return_value=(0, ["ok"], {"ok": True})) as m:
            rc, _, _ = rv._dispatch_item(
                item, args, pathlib.Path("z.zip"), "a" * 64, "c1", pathlib.Path("att"), 1, pathlib.Path("a.log")
            )
            self.assertEqual(rc, 0)
            m.assert_called_once()

    def test_wait_for_idle_exempts_only_owned_zenoh_process_tree(self) -> None:
        import _verification_env as ve
        with mock.patch.object(ve.os, "name", "nt"), \
                mock.patch.object(ve, "list_process_tree_pids", return_value={"1000", "1001", "1002"}), \
                mock.patch.object(ve.time, "sleep", return_value=None):
            with mock.patch.object(ve, "list_active_processes", return_value=[("rmw_zenohd.exe", "1002")]):
                ve.wait_for_idle_toolchain(poll_seconds=0.0, max_wait_seconds=0.0, ignored_tree_root_pids=(1000,))
            with mock.patch.object(ve, "list_active_processes", return_value=[("rmw_zenohd.exe", "1002"), ("rmw_zenohd.exe", "2002")]):
                with self.assertRaisesRegex(RuntimeError, "rmw_zenohd.exe"):
                    ve.wait_for_idle_toolchain(poll_seconds=0.0, max_wait_seconds=0.0, ignored_tree_root_pids=(1000,))

    def test_launch_zenoh_router_passes_custom_ros2_root(self) -> None:
        import _verification_action_interop as vai
        with tempfile.TemporaryDirectory() as directory:
            custom_root = pathlib.Path(directory) / "custom-ros2"
            ros2_root = custom_root / "ros2_lyrical"
            router_exe = ros2_root / "Lib" / "rmw_zenoh_cpp" / "rmw_zenohd.exe"
            router_exe.parent.mkdir(parents=True)
            router_exe.write_bytes(b"exe")
            with mock.patch.object(vai.subprocess, "Popen") as mock_popen:
                vai.launch_zenoh_router_with_env(
                    distro="lyrical", ros2_windows_root=custom_root,
                    router_log=pathlib.Path(directory) / "router.log", extra_env={}, unset_env=(),
                )
            cmd = mock_popen.call_args.args[0]
            idx = cmd.index("--ros2-root")
            self.assertEqual(pathlib.Path(cmd[idx + 1]), ros2_root.resolve())
            self.assertEqual(pathlib.Path(cmd[-1]), router_exe.resolve())


if __name__ == "__main__":
    unittest.main()
