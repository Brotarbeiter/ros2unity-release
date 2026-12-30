# Copyright (c) 2026 Jianbin Liu.
#
# Modifications by Jianbin Liu:
# - Added coverage for the explicit Visual Studio version selection of the ROS 2 environment launchers.
# - Added coverage for dropping Git mingw64 from the inherited PATH.

"""Visual Studio selection and PATH filtering of Enter-Ros2{Humble,Jazzy,Lyrical}Env.py without real installations."""

import importlib.util
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock


ENV_DIR = pathlib.Path(__file__).resolve().parents[2] / "env"
LAUNCHERS = ("Enter-Ros2HumbleEnv.py", "Enter-Ros2JazzyEnv.py", "Enter-Ros2LyricalEnv.py")
VSWHERE = pathlib.Path(r"C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe")


def load_launcher(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_").removesuffix(".py"), ENV_DIR / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VisualStudioSelectionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.dev_cmds = {
            "[17.0,18.0)": self.root / "VS2022" / "Common7" / "Tools" / "VsDevCmd.bat",
            "[18.0,19.0)": self.root / "VS18" / "Common7" / "Tools" / "VsDevCmd.bat",
        }

    def resolve(self, module, installed, vs_version, explicit_path=""):
        """Resolve with vswhere reporting only the installed version ranges."""
        existing = {VSWHERE} | {self.dev_cmds[version_range] for version_range in installed}
        if explicit_path:
            existing.add(pathlib.Path(explicit_path))

        def run(command, **kwargs):
            version_range = command[command.index("-version") + 1]
            path = self.dev_cmds[version_range].parents[2] if version_range in installed else ""
            return subprocess.CompletedProcess(command, 0, stdout=f"{path}\n", stderr="")

        with mock.patch.object(module.subprocess, "run", side_effect=run), \
                mock.patch.object(pathlib.Path, "exists", lambda path: path in existing):
            return module.resolve_vs_dev_cmd(explicit_path, vs_version)

    def test_default_selects_vs2022_when_both_are_installed(self):
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                selected = self.resolve(module, {"[17.0,18.0)", "[18.0,19.0)"}, "2022")
                self.assertEqual(selected, self.dev_cmds["[17.0,18.0)"].resolve())

    def test_default_fails_without_fallback_when_only_vs2026_is_installed(self):
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                with self.assertRaisesRegex(RuntimeError, "Visual Studio 2022 VsDevCmd.bat not found"):
                    self.resolve(module, {"[18.0,19.0)"}, "2022")

    def test_explicit_2026_selects_vs2026(self):
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                selected = self.resolve(module, {"[17.0,18.0)", "[18.0,19.0)"}, "2026")
                self.assertEqual(selected, self.dev_cmds["[18.0,19.0)"].resolve())

    def test_explicit_2026_fails_when_only_vs2022_is_installed(self):
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                with self.assertRaisesRegex(RuntimeError, "Visual Studio 2026 VsDevCmd.bat not found"):
                    self.resolve(module, {"[17.0,18.0)"}, "2026")

    def test_vs_dev_cmd_overrides_the_version_selection(self):
        explicit = self.root / "Custom" / "VsDevCmd.bat"
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                selected = self.resolve(module, {"[17.0,18.0)"}, "2026", str(explicit))
                self.assertEqual(selected, explicit.resolve())

    def test_version_choices_are_2022_and_2026(self):
        for name in LAUNCHERS:
            with self.subTest(name):
                self.assertEqual(sorted(load_launcher(name).VS_VERSIONS), ["2022", "2026"])


class PathFilterTest(unittest.TestCase):
    def test_git_mingw64_is_dropped_from_the_inherited_path(self):
        pinned = r"C:\ros2\.pixi\envs\default\Library\bin"
        inherited = r"C:\Program Files\Git\cmd;C:\Program Files\Git\mingw64\bin;C:\Windows\System32"
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                with mock.patch.object(module.os, "pathsep", ";"):
                    merged = module.merge_clean_path([pinned], inherited).split(";")
                self.assertEqual(merged, [pinned, r"C:\Program Files\Git\cmd", r"C:\Windows\System32"])

    def test_segment_matching_keeps_unrelated_names_and_drops_conda_dirs(self):
        pinned = r"C:\ros2\bin"
        inherited = (
            r"D:\work\secondary\bin;D:\docs\conda-notes\tools;"
            r"C:\Users\dev\anaconda3\Scripts;C:\Users\dev\Python311"
        )
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                with mock.patch.object(module.os, "pathsep", ";"):
                    merged = module.merge_clean_path([pinned], inherited).split(";")
                self.assertEqual(merged, [pinned, r"D:\work\secondary\bin", r"D:\docs\conda-notes\tools"])

    def test_rmw_implementation_override_is_preserved_for_all_distros(self):
        for name in LAUNCHERS:
            with self.subTest(name):
                module = load_launcher(name)
                overrides = module.collect_ros_discovery_overrides({"RMW_IMPLEMENTATION": "rmw_zenoh_cpp"})
                self.assertEqual(overrides, {"RMW_IMPLEMENTATION": "rmw_zenoh_cpp"})
                env = {"PATH": r"C:\Windows\System32"}
                root = pathlib.Path(r"C:\ros2")
                module.pin_ros_environment(env, root, root / ".pixi", root / "python.exe", root / "tmp", overrides)
                self.assertEqual(env["RMW_IMPLEMENTATION"], "rmw_zenoh_cpp")

    def test_call_batch_rejects_cmd_metacharacters_in_path(self):
        module = load_launcher(LAUNCHERS[0])
        with self.assertRaisesRegex(RuntimeError, "Unsafe cmd.exe metacharacter"):
            module.call_batch_and_capture_env(pathlib.Path(r"C:\bad&dir\setup.bat"), [], {}, "test setup")


if __name__ == "__main__":
    unittest.main()
