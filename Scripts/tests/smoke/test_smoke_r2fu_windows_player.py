from __future__ import annotations

import importlib.util
import pathlib
import shutil
import tempfile
import unittest
import zipfile
from unittest import mock


SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "smoke" / "smoke_r2fu_windows_player.py"
SPEC = importlib.util.spec_from_file_location("smoke_r2fu_windows_player", SCRIPT_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Cannot load {SCRIPT_PATH}")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class SmokeR2FUWindowsPlayerTests(unittest.TestCase):
    def test_parse_args_records_target_and_upm_mode_options(self) -> None:
        args = MODULE.parse_args(["--target", "linux", "--no-upm", "--scripting-backend", "il2cpp"])

        self.assertEqual(args.target, "linux")
        self.assertTrue(args.no_upm)
        self.assertEqual(args.scripting_backend, "il2cpp")
        self.assertEqual(args.wsl2_distro, "Ubuntu")
        self.assertEqual(args.ros_domain_id, 0)
        self.assertIn("ubuntu_wsl2_x86_64", str(args.artifact_zip))

    def test_generated_probe_contains_lifecycle_and_internal_pubsub_markers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            MODULE.write_smoke_sources(root, "/probe", "payload")
            behaviour = (root / "Assets/R2FUPlayerSmoke/R2FUPlayerSmokeBehaviour.cs").read_text()
            builder = (root / "Assets/Editor/R2FUPlayerSmokeBuilder.cs").read_text()

            self.assertIn(MODULE.MARKER_SAME_PROCESS_LIFECYCLE, behaviour)
            self.assertIn("DestroyNow", behaviour)
            self.assertIn("NativeReleaseResult.TerminalFailure", behaviour)
            self.assertIn("RetryPendingContextShutdown", behaviour)
            self.assertIn(MODULE.MARKER_INTERNAL_PUBSUB, behaviour)
            self.assertNotIn("smoke.AddComponent<ROS2UnityComponent>()", builder)
            self.assertIn("BuildTarget.StandaloneLinux64", builder)
            self.assertIn("SetScriptingBackend", builder)

    def test_player_and_echo_nonzero_exit_codes_fail(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "External echo failed with exit code 7"):
            MODULE.require_success_exit_code(7, "External echo")
        with self.assertRaisesRegex(RuntimeError, "Player failed with exit code 3"):
            MODULE.require_success_exit_code(3, "Player")

    def test_exit_codes_distinguish_unverified_linux_from_failure(self) -> None:
        self.assertEqual(MODULE.EXIT_SUCCESS, 0)
        self.assertEqual(MODULE.EXIT_FAILURE, 1)
        self.assertEqual(MODULE.EXIT_UNVERIFIED, 2)

    def test_linux_player_uses_a_clean_environment_without_ros_profile_sourcing(self) -> None:
        command = MODULE.build_linux_player_command(
            player_linux_path="/tmp/player/R2FUPlayerSmoke.x86_64",
            log_linux_path="/tmp/player.log",
            done_linux_path="/tmp/done",
            rmw_implementation="rmw_fastrtps_cpp",
            ros_domain_id=134,
        )

        self.assertIn("env -i", command)
        self.assertIn("PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", command)
        self.assertIn("ROS_DOMAIN_ID=134", command)
        self.assertIn("RMW_IMPLEMENTATION=rmw_fastrtps_cpp", command)
        self.assertNotIn("/opt/ros/", command)

    def test_linux_player_launch_uses_clean_command_and_matches_echo_domain(self) -> None:
        with mock.patch.object(
            MODULE.subprocess, "check_output", side_effect=["/player", "/player.log", "/done"]
        ) as check_output, mock.patch.object(MODULE.subprocess, "Popen", return_value=mock.sentinel.player) as popen:
            result = MODULE.launch_linux_player(
                pathlib.Path("C:/player/R2FUPlayerSmoke.x86_64"),
                pathlib.Path("C:/player.log"),
                pathlib.Path("C:/done"),
                "Ubuntu",
                "jazzy",
                None,
                134,
            )

        self.assertIs(result, mock.sentinel.player)
        launch_command = popen.call_args.args[0]
        # "-e" passes argv unchanged; "--" re-parses it in the login shell and drops backslashes.
        self.assertEqual(launch_command[:8], ["wsl.exe", "-d", "Ubuntu", "-e", "bash", "--noprofile", "--norc", "-c"])
        for call in check_output.call_args_list:
            self.assertEqual(call.args[0][:5], ["wsl.exe", "-d", "Ubuntu", "-e", "wslpath"])
        self.assertIn("SDL_VIDEODRIVER=dummy", launch_command[-1])
        self.assertIn("ROS_DOMAIN_ID=134", launch_command[-1])
        echo_command = MODULE.build_linux_echo_command(
            ros_distro="jazzy", topic="/probe", rmw_implementation=None, ros_domain_id=134
        )
        self.assertIn("ROS_DOMAIN_ID=134", echo_command)
        for name in (
            "ROS_DISCOVERY_SERVER",
            "ROS_AUTOMATIC_DISCOVERY_RANGE",
            "ROS_STATIC_PEERS",
            "ROS_LOCALHOST_ONLY",
            "FASTRTPS_DEFAULT_PROFILES_FILE",
            "FASTDDS_DEFAULT_PROFILES_FILE",
            "CYCLONEDDS_URI",
            "RMW_IMPLEMENTATION",
        ):
            self.assertIn(f"unset {name};", echo_command)
        echo_with_rmw = MODULE.build_linux_echo_command(
            ros_distro="jazzy", topic="/probe", rmw_implementation="rmw_zenoh_cpp", ros_domain_id=134
        )
        self.assertLess(
            echo_with_rmw.index("unset RMW_IMPLEMENTATION;"),
            echo_with_rmw.index("export RMW_IMPLEMENTATION=rmw_zenoh_cpp;"),
        )
        self.assertNotIn("source /opt/ros", launch_command[-1])

    def test_artifact_provenance_reads_sha_from_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            zip_path = pathlib.Path(directory) / "artifact.zip"
            with zipfile.ZipFile(zip_path, "w") as archive:
                archive.writestr(
                    "Ros2ForUnity/metadata_ros2_for_unity.xml",
                    "<ros2_for_unity><version><sha>abc123</sha></version></ros2_for_unity>",
                )

            self.assertEqual(MODULE.artifact_r2fu_commit(zip_path), "abc123")

    def test_find_unity_editor_prefers_newest_unity6_with_target_support(self) -> None:
        # version -> installed (engine, backend) variations
        editors = {
            "2019.4.41f2": [("windowsstandalonesupport", "mono"), ("LinuxStandaloneSupport", "mono")],
            "6000.0.74f1": [("windowsstandalonesupport", "mono"), ("windowsstandalonesupport", "il2cpp")],
            "6000.3.14f1": [
                ("windowsstandalonesupport", "mono"),
                ("windowsstandalonesupport", "il2cpp"),
                ("LinuxStandaloneSupport", "mono"),
                ("LinuxStandaloneSupport", "il2cpp"),
            ],
            "6000.4.2f1": [("windowsstandalonesupport", "mono"), ("LinuxStandaloneSupport", "mono")],
            "6000.10.1f1": [
                ("windowsstandalonesupport", "mono"),
                ("LinuxStandaloneSupport", "mono"),
                ("LinuxStandaloneSupport", "il2cpp"),
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            hub = pathlib.Path(directory)
            for version, variations in editors.items():
                editor = hub / version / "Editor"
                editor.mkdir(parents=True)
                (editor / "Unity.exe").write_bytes(b"")
                for engine, backend in variations:
                    (editor / "Data" / "PlaybackEngines" / engine / "Variations" / backend).mkdir(parents=True)

            def pick(target: str, backend: str) -> str:
                return MODULE.find_unity_editor(target, backend, hub).parts[-3]

            self.assertEqual(pick("windows", "mono"), "6000.10.1f1")
            self.assertEqual(pick("windows", "il2cpp"), "6000.3.14f1")
            self.assertEqual(pick("linux", "mono"), "6000.10.1f1")
            # Linux IL2CPP stays on the Editor line its toolchain packages were verified with.
            self.assertEqual(pick("linux", "il2cpp"), "6000.3.14f1")

            shutil.rmtree(hub / "6000.3.14f1")
            with self.assertRaisesRegex(FileNotFoundError, "linux il2cpp build support from the verified 6000.3.x line"):
                pick("linux", "il2cpp")

    def test_linux_il2cpp_project_gets_toolchain_packages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "UnityProject" / "Packages").mkdir(parents=True)
            MODULE.write_linux_il2cpp_manifest(root / "UnityProject")
            manifest = MODULE.json.loads((root / "UnityProject" / "Packages" / "manifest.json").read_text(encoding="utf-8"))

        dependencies = manifest["dependencies"]
        self.assertEqual(dependencies["com.unity.toolchain.win-x86_64-linux"], "1.1.1")
        self.assertEqual(dependencies["com.unity.sdk.linux-x86_64"], "1.1.1")
        self.assertEqual(dependencies["com.unity.modules.jsonserialize"], "1.0.0")

    def test_ensure_under_accepts_descendant_and_rejects_escape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            child = root / "nested" / "run"
            self.assertEqual(MODULE.ensure_under(root, root, "scratch"), root.resolve())
            self.assertEqual(MODULE.ensure_under(child, root, "scratch"), child.resolve())
            with self.assertRaisesRegex(ValueError, "must stay under"):
                MODULE.ensure_under(root.parent / "outside", root, "scratch")

    def test_env_with_rmw_sets_zenoh_retry_default_without_overriding(self) -> None:
        base = {"PATH": "C:/bin"}
        self.assertIs(MODULE.env_with_rmw(base, None), base)
        zenoh = MODULE.env_with_rmw(base, "rmw_zenoh_cpp")
        self.assertEqual(zenoh["RMW_IMPLEMENTATION"], "rmw_zenoh_cpp")
        self.assertEqual(zenoh["ZENOH_ROUTER_CHECK_ATTEMPTS"], "10")
        overridden = MODULE.env_with_rmw({"ZENOH_ROUTER_CHECK_ATTEMPTS": "3"}, "rmw_zenoh_cpp")
        self.assertEqual(overridden["ZENOH_ROUTER_CHECK_ATTEMPTS"], "3")
        cyclone = MODULE.env_with_rmw(base, "rmw_cyclonedds_cpp")
        self.assertEqual(cyclone["RMW_IMPLEMENTATION"], "rmw_cyclonedds_cpp")

    def test_sanitized_unity_env_removes_cyclonedds_uri(self) -> None:
        with mock.patch.dict(MODULE.os.environ, {"CYCLONEDDS_URI": "file:///stale.xml"}, clear=False):
            env, removed = MODULE.sanitized_unity_env()
        self.assertNotIn("CYCLONEDDS_URI", env)
        self.assertEqual(removed["CYCLONEDDS_URI"], "file:///stale.xml")

    def test_sanitized_echo_env_removes_cyclonedds_uri_and_sets_rmw(self) -> None:
        base = {"PATH": "C:/bin", "CYCLONEDDS_URI": "file:///stale.xml", "ROS_DOMAIN_ID": "7"}
        env = MODULE.sanitized_echo_env(base, "rmw_cyclonedds_cpp")
        self.assertNotIn("CYCLONEDDS_URI", env)
        self.assertEqual(env["RMW_IMPLEMENTATION"], "rmw_cyclonedds_cpp")
        self.assertEqual(env["ROS_DOMAIN_ID"], "7")
        self.assertEqual(base["CYCLONEDDS_URI"], "file:///stale.xml")

    def test_assert_artifact_supports_rmw_cyclonedds(self) -> None:
        idx_pkg = "ament_index/resource_index/packages/rmw_cyclonedds_cpp"
        idx_ts = "ament_index/resource_index/rmw_typesupport/rmw_cyclonedds_cpp"
        sa_share = "StreamingAssets/Ros2ForUnity/share/"
        with tempfile.TemporaryDirectory() as directory:
            for target, prefix, libs in (
                ("windows", "Ros2ForUnity/Plugins/Windows/x86_64/", ("ddsc.dll", "rmw_cyclonedds_cpp.dll")),
                ("linux", "Ros2ForUnity/Plugins/Linux/x86_64/", ("libddsc.so", "librmw_cyclonedds_cpp.so")),
            ):
                # 1. Valid StreamingAssets layout passes.
                good_zip = pathlib.Path(directory) / f"good-{target}.zip"
                with zipfile.ZipFile(good_zip, "w") as archive:
                    for lib in libs:
                        archive.writestr(prefix + lib, b"")
                    archive.writestr(sa_share + idx_pkg, "")
                    archive.writestr(sa_share + idx_ts, "")
                MODULE.assert_artifact_supports_rmw(good_zip, target, "rmw_cyclonedds_cpp")

                # 2. StreamingAssets present without Cyclone index fails even if Plugins fallback has it.
                split_zip = pathlib.Path(directory) / f"split-{target}.zip"
                with zipfile.ZipFile(split_zip, "w") as archive:
                    for lib in libs:
                        archive.writestr(prefix + lib, b"")
                    archive.writestr(sa_share + "ament_index/resource_index/rmw_typesupport/rmw_fastrtps_cpp", "")
                    archive.writestr(prefix + "share/" + idx_pkg, "")
                    archive.writestr(prefix + "share/" + idx_ts, "")
                with self.assertRaisesRegex(RuntimeError, f"{sa_share}{idx_ts}"):
                    MODULE.assert_artifact_supports_rmw(split_zip, target, "rmw_cyclonedds_cpp")

                # 3. Fallback Plugins share passes only when StreamingAssets share is absent.
                fallback_zip = pathlib.Path(directory) / f"fallback-{target}.zip"
                with zipfile.ZipFile(fallback_zip, "w") as archive:
                    for lib in libs:
                        archive.writestr(prefix + lib, b"")
                    archive.writestr(prefix + "share/" + idx_pkg, "")
                    archive.writestr(prefix + "share/" + idx_ts, "")
                MODULE.assert_artifact_supports_rmw(fallback_zip, target, "rmw_cyclonedds_cpp")

                # 4. Missing ddsc fails.
                missing_lib_zip = pathlib.Path(directory) / f"nolib-{target}.zip"
                with zipfile.ZipFile(missing_lib_zip, "w") as archive:
                    archive.writestr(prefix + libs[1], b"")
                    archive.writestr(sa_share + idx_pkg, "")
                    archive.writestr(sa_share + idx_ts, "")
                with self.assertRaisesRegex(RuntimeError, libs[0]):
                    MODULE.assert_artifact_supports_rmw(missing_lib_zip, target, "rmw_cyclonedds_cpp")

    def test_linux_echo_command_exports_rmw_cyclonedds_cpp(self) -> None:
        command = MODULE.build_linux_echo_command(
            ros_distro="jazzy", topic="/probe", rmw_implementation="rmw_cyclonedds_cpp", ros_domain_id=42
        )
        self.assertLess(
            command.index("unset RMW_IMPLEMENTATION;"),
            command.index("export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp;"),
        )

    def test_assert_no_native_load_errors_rejects_missing_library_markers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            clean_log = pathlib.Path(directory) / "clean.log"
            clean_log.write_text("R2FU_UNITY_PLAYER_RUN_PASS\n", encoding="utf-8")
            MODULE.assert_no_native_load_errors(clean_log)

            for marker in ("DllNotFoundException", "UnsatisfiedLinkError"):
                bad_log = pathlib.Path(directory) / f"{marker}.log"
                bad_log.write_text(f"System.{marker}: rcl\n", encoding="utf-8")
                with self.assertRaisesRegex(RuntimeError, marker):
                    MODULE.assert_no_native_load_errors(bad_log)

            with self.assertRaisesRegex(RuntimeError, "not found"):
                MODULE.assert_no_native_load_errors(pathlib.Path(directory) / "missing.log")

    def test_run_logged_kills_process_tree_on_timeout_using_file_stdout(self) -> None:
        fake_proc = mock.Mock()
        fake_proc.pid = 4321
        fake_proc.returncode = -1
        fake_proc.wait.side_effect = [MODULE.subprocess.TimeoutExpired(["unity"], 5), -1]
        with tempfile.TemporaryDirectory() as directory:
            log_path = pathlib.Path(directory) / "editor.log"
            with (
                mock.patch.object(MODULE.subprocess, "Popen", return_value=fake_proc) as popen,
                mock.patch.object(MODULE._smoke_process_runners, "kill_process_tree") as kill_tree,
            ):
                with self.assertRaisesRegex(RuntimeError, "timed out after 5 seconds"):
                    MODULE.run_logged("unity build", ["unity"], pathlib.Path(directory), log_path, 5)
            self.assertNotEqual(popen.call_args.kwargs["stdout"], MODULE.subprocess.PIPE)
            kill_tree.assert_called_once_with(4321)
            self.assertIn("timedOutAfterSeconds: 5", log_path.read_text(encoding="utf-8"))

    def test_launch_zenoh_router_closes_parent_log_handle(self) -> None:
        captured = {}

        def fake_popen(*_args, **kwargs):
            captured["stdout"] = kwargs["stdout"]
            return mock.sentinel.router

        with tempfile.TemporaryDirectory() as directory:
            log_path = pathlib.Path(directory) / "router.log"
            with mock.patch.object(MODULE.subprocess, "Popen", side_effect=fake_popen):
                result = MODULE.launch_zenoh_router(pathlib.Path("enter.py"), pathlib.Path("rmw_zenohd.exe"), log_path)
            self.assertIs(result, mock.sentinel.router)
            self.assertTrue(captured["stdout"].closed)

    def test_stop_linux_process_uses_wsl_exec_pkill(self) -> None:
        with mock.patch.object(MODULE.subprocess, "run") as run_mock:
            MODULE.stop_linux_process("Ubuntu", r"/20261230\-120000/Player/R2FUPlayerSmoke\.x86_64")
        self.assertEqual(
            run_mock.call_args.args[0],
            [
                "wsl.exe", "-d", "Ubuntu", "-e", "pkill", "-KILL", "-f", "--",
                r"/20261230\-120000/Player/R2FUPlayerSmoke\.x86_64",
            ],
        )


if __name__ == "__main__":
    unittest.main()
