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

    def test_finish_interop_server_terminates_immediately_on_client_failure_and_handles_timeout(self) -> None:
        import subprocess
        import _verification_env as ve
        proc_fail = mock.Mock(returncode=None)
        proc_fail.poll.return_value = None

        def _term_fail(p):
            p.returncode = -9
            p.poll.return_value = -9

        with mock.patch.object(ve, "terminate_process_tree", side_effect=_term_fail) as mock_term:
            rc, timed_out = ve.finish_interop_server(proc_fail, client_rc=2, timeout_s=45.0)
        self.assertEqual((rc, timed_out), (-9, False))
        proc_fail.wait.assert_not_called()
        mock_term.assert_called_once_with(proc_fail)

        proc_hang = mock.Mock(returncode=None)
        proc_hang.wait.side_effect = subprocess.TimeoutExpired(cmd="srv", timeout=45.0)
        with mock.patch.object(ve, "terminate_process_tree") as mock_term_hang:
            rc2, timed_out2 = ve.finish_interop_server(proc_hang, client_rc=0, timeout_s=45.0)
        self.assertEqual((rc2, timed_out2), (124, True))
        mock_term_hang.assert_called_once_with(proc_hang)

    def test_player_interop_preserves_failure_details_and_continues_to_il2cpp(self) -> None:
        import json
        import subprocess
        import _verification_action_interop as vai
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            probe_dir = root / "r2fu" / "tests" / "UnityTestHost" / "Probes" / "ReleaseFeatures"
            (probe_dir / "Interop").mkdir(parents=True)
            for name in ("ReleaseActionPlayerProbe.cs", "ReleaseActionPlayerProbe.Interop.cs", "ReleaseActionPlayerBuilder.cs"):
                (probe_dir / name).write_text("// stub\n", encoding="utf-8")
            (probe_dir / "Interop" / "rclpy_action.py").write_text("# stub\n", encoding="utf-8")
            attempt_dir = root / "att"
            attempt_dir.mkdir()
            attempt_log = attempt_dir / "attempt-1.log"
            created_procs: list[mock.Mock] = []

            def fake_build(*, unity_editor, host_dir, out_exe, target, backend, attempt_dir, env, unset_env):
                out_exe.parent.mkdir(parents=True, exist_ok=True)
                out_exe.write_bytes(b"exe")
                return 0, ["build", backend]

            def fake_popen(cmd, **kwargs):
                p = mock.Mock(returncode=None)
                p.poll.return_value = None
                idx = len(created_procs)
                created_procs.append(p)
                if idx == 1:
                    # Mono Direction B server hangs on wait() -> must map to 124 without raising.
                    p.wait.side_effect = subprocess.TimeoutExpired(cmd="pl", timeout=60.0)
                else:
                    p.wait.return_value = 0
                stdout_f = kwargs.get("stdout")
                if stdout_f is not None and idx == 2:
                    stdout_f.write("RCLPY_SERVER_DONE\n")
                elif stdout_f is not None and idx == 3:
                    stdout_f.write("RMW: rmw_fastrtps_cpp\nRV_PLAYER_RCLPY_SERVER_PASS\nRV_PLAYER_PROBE_ALL_PASS\n")
                return p

            def fake_run_cmd(cmd, log_path, *, cwd, env=None, unset_env=(), timeout_seconds=None):
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.write_text("driver\n", encoding="utf-8")
                if "-rvActionMode" in cmd:
                    pl_log = pathlib.Path(cmd[cmd.index("-logFile") + 1])
                    if "mono" in pl_log.name:
                        pl_log.write_text("RMW: rmw_fastrtps_cpp\nfail\n", encoding="utf-8")
                        return 2
                    pl_log.write_text(
                        "RMW: rmw_fastrtps_cpp\nRV_PLAYER_RCLPY_CLIENT_ROUNDTRIP_PASS\n"
                        "RV_PLAYER_RCLPY_CLIENT_CANCEL_PASS\nRV_PLAYER_PROBE_ALL_PASS\n",
                        encoding="utf-8",
                    )
                    return 0
                log_path.write_text("RCLPY_CLIENT_CS_SERVER_ROUNDTRIP_PASS\nRCLPY_CLIENT_CS_SERVER_CANCEL_PASS\n", encoding="utf-8")
                return 0

            def fake_term(p):
                p.returncode = -9
                p.poll.return_value = -9

            item = {"id": "actions-player-rclpy-jazzy-windows", "platform": "windows_x86_64", "distro": "jazzy", "rmw": "rmw_fastrtps_cpp"}
            with mock.patch.object(vai, "ensure_prepared_host", return_value={"zipSha256": "a" * 64}), \
                    mock.patch.object(vai, "build_action_player", side_effect=fake_build), \
                    mock.patch.object(vai, "wait_ready_file", return_value=None), \
                    mock.patch.object(vai.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(vai, "run_cmd", side_effect=fake_run_cmd), \
                    mock.patch.object(vai, "terminate_process_tree", side_effect=fake_term), \
                    mock.patch("_verification_env.terminate_process_tree", side_effect=fake_term):
                rc, _, res = vai.run_player_rclpy_action_interop(
                    item, r2fu_root=root / "r2fu", zip_path=root / "z.zip", zip_sha256="a" * 64,
                    test_source_commit="c1", unity_editor=root / "Unity.exe",
                    scratch_root=root / "sc", attempt_dir=attempt_dir, attempt_num=1,
                    attempt_log=attempt_log, wsl2_distro="Ubuntu",
                )
            self.assertEqual(rc, 1)
            # Mono Direction A client failed (rc=2) -> server terminated immediately without wait().
            created_procs[0].wait.assert_not_called()
            self.assertEqual(res["mono"]["playerClientRclpyServer"]["rcPlayer"], 2)
            self.assertEqual(res["mono"]["playerClientRclpyServer"]["rcPy"], -9)
            self.assertIn("playerLog", res["mono"]["playerClientRclpyServer"])
            self.assertIn("pyLog", res["mono"]["playerClientRclpyServer"])
            # Mono Direction B still ran and recorded server timeout (124) without raising.
            self.assertEqual(res["mono"]["rclpyClientPlayerServer"]["rcPlayer"], 124)
            self.assertTrue(res["mono"]["rclpyClientPlayerServer"]["serverTimedOut"])
            # IL2CPP still ran and passed after Mono failed.
            self.assertTrue(res["il2cpp"]["playerClientRclpyServer"]["ok"])
            self.assertTrue(res["il2cpp"]["rclpyClientPlayerServer"]["ok"])
            logged = json.loads(attempt_log.read_text(encoding="utf-8"))
            self.assertIn("mono", logged)
            self.assertIn("il2cpp", logged)

    def test_rclpy_interop_windows_and_linux_preserve_both_directions_on_failure(self) -> None:
        import json
        import subprocess
        import zipfile
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            interop_src = root / "r2fu" / "tests" / "UnityTestHost" / "Probes" / "ReleaseFeatures" / "Interop"
            interop_src.mkdir(parents=True)
            (interop_src / "Program.cs").write_text("// stub\n", encoding="utf-8")
            (interop_src / "rclpy_action.py").write_text("# stub\n", encoding="utf-8")

            for platform, native_sub, tfm, mod, runner in (
                ("windows_x86_64", "Windows/x86_64", "net10.0", vf, vf.run_rclpy_action_interop),
                ("ubuntu_wsl2_x86_64", "Linux/x86_64", "net8.0", vwa, vwa.run_rclpy_action_interop_linux),
            ):
                zp = root / f"{platform}.zip"
                with zipfile.ZipFile(zp, "w") as zf:
                    zf.writestr("Ros2ForUnity/Plugins/ros2cs_core.dll", b"dll")
                    zf.writestr(f"Ros2ForUnity/Plugins/{native_sub}/libx.bin", b"bin")
                    zf.writestr("StreamingAssets/Ros2ForUnity/share/ok.txt", b"ok")
                att = root / f"att-{platform}"
                att.mkdir()
                procs: list[mock.Mock] = []

                def fake_popen(cmd, **kwargs):
                    p = mock.Mock(returncode=None)
                    p.poll.return_value = None
                    if len(procs) == 1:
                        p.wait.side_effect = subprocess.TimeoutExpired(cmd="srv", timeout=45.0)
                    procs.append(p)
                    return p

                def fake_run(cmd, log_path, *, cwd, env=None, unset_env=(), timeout_seconds=None):
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    log_path.write_text("out\n", encoding="utf-8")
                    if log_path.name == "dotnet-build.log":
                        (cwd / "bin" / "Release" / tfm).mkdir(parents=True, exist_ok=True)
                        return 0
                    if log_path.name == "cs-client-py-server.cs.log":
                        return 3
                    return 0

                def fake_term(p):
                    p.returncode = -9
                    p.poll.return_value = -9

                item = {"id": f"ip-{platform}", "platform": platform, "distro": "jazzy", "rmw": "rmw_fastrtps_cpp"}
                patches = [
                    mock.patch.object(mod, "wait_for_idle_toolchain", return_value=None),
                    mock.patch.object(mod, "wait_ready_file", return_value=None),
                    mock.patch.object(mod, "run_cmd", side_effect=fake_run),
                    mock.patch.object(mod.subprocess, "Popen", side_effect=fake_popen),
                    mock.patch.object(mod, "terminate_process_tree", side_effect=fake_term),
                    mock.patch("_verification_env.terminate_process_tree", side_effect=fake_term),
                ]
                if platform == "ubuntu_wsl2_x86_64":
                    patches.append(mock.patch.object(vwa, "win_to_wsl_path", side_effect=lambda d, p: p.as_posix()))
                with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
                    if len(patches) == 7:
                        with patches[6]:
                            rc, _, summary = runner(
                                item, r2fu_root=root / "r2fu", zip_path=zp, scratch_root=root / f"sc-{platform}",
                                attempt_dir=att, attempt_num=1, attempt_log=att / "attempt-1.log", wsl2_distro="Ubuntu",
                            )
                    else:
                        rc, _, summary = runner(
                            item, r2fu_root=root / "r2fu", zip_path=zp, scratch_root=root / f"sc-{platform}",
                            attempt_dir=att, attempt_num=1, attempt_log=att / "attempt-1.log", wsl2_distro="Ubuntu",
                        )
                self.assertEqual(rc, 1)
                procs[0].wait.assert_not_called()
                self.assertEqual(summary["csClientRclpyServer"]["rcCs"], 3)
                self.assertEqual(summary["csClientRclpyServer"]["rcPy"], -9)
                self.assertIn("csLog", summary["csClientRclpyServer"])
                self.assertIn("pyLog", summary["csClientRclpyServer"])
                self.assertEqual(summary["rclpyClientCsServer"]["rcCs"], 124)
                self.assertTrue(summary["rclpyClientCsServer"]["serverTimedOut"])
                self.assertIn("csLog", summary["rclpyClientCsServer"])
                self.assertIn("pyLog", summary["rclpyClientCsServer"])
                saved = json.loads((att / "attempt-1.log").read_text(encoding="utf-8"))
                self.assertEqual(saved["rclpyClientCsServer"]["rcCs"], 124)


if __name__ == "__main__":
    unittest.main()
