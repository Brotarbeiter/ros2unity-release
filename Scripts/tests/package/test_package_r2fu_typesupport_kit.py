#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
import uuid
import zipfile
from unittest import mock


SCRIPTS = pathlib.Path(__file__).resolve().parents[2]
WORKSPACE_BUILD_ROOT = SCRIPTS.parent / ".build"
sys.path.insert(0, str(SCRIPTS / "package"))
import package_r2fu_typesupport_kit as kit
import package_r2fu_windows_zip as packager

MVID = uuid.UUID("12345678-1234-5678-9abc-def012345678")
ROS2_ROOT = "C:\\ros2_test\\ros2-windows"
COMMON = "lib/dotnet/ros2cs_common.dll"
EXCLUDED = (
    "COLCON_IGNORE",
    "local_setup.bat",
    "bin/ros2cs_native.dll",
    "bin/tf2.dll",
    "lib/dotnet/ros2cs_core.dll",
    "lib/ros2cs_native.lib",
    "lib/tests/nunit.framework.dll",
    "lib/site-packages/std_msgs/std_msgs_s.pyd",
    "lib/site-packages/std_msgs/__pycache__/x.cpython-312.pyc",
    "share/ament_index/resource_index/packages/ros2cs_core",
    "share/ament_index/resource_index/packages/tf2_ros",
    "share/ament_index/resource_index/parent_prefix_path/std_msgs",
    "share/ros2cs_core/cmake/ros2cs_coreConfig.cmake",
    "share/tf2_ros/package.xml",
    "standalone/rcl.dll",
)
MESSAGE_DLL = "bin/std_msgs__rosidl_typesupport_c.dll"
KIT_ONLY_DLL = "bin/std_msgs__rosidl_generator_py.dll"
PYTHON_EXPORT = "share/std_msgs/cmake/export_std_msgs__rosidl_generator_pyExport.cmake"


def assembly_bytes() -> bytes:
    """Return the smallest CLI metadata root with a #GUID stream after another stream."""
    version = b"v4.0.30319\0\0"
    streams = [(b"#Strings\0\0\0\0", b"\0" * 4), (b"#GUID\0\0\0", MVID.bytes_le)]
    offset = 16 + len(version) + 4 + sum(8 + len(name) for name, _ in streams)
    headers, bodies = b"", b""
    for name, body in streams:
        headers += (offset + len(bodies)).to_bytes(4, "little") + len(body).to_bytes(4, "little") + name
        bodies += body
    root = b"BSJB" + b"\1\0\1\0" + b"\0" * 4 + len(version).to_bytes(4, "little") + version
    return b"MZ" + root + b"\0\0" + len(streams).to_bytes(2, "little") + headers + bodies


class TypesupportKitTest(unittest.TestCase):
    def setUp(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT)
        self.addCleanup(directory.cleanup)
        self.root = pathlib.Path(directory.name)
        self.install = self.root / "install"
        self.asset = self.root / "asset" / "Ros2ForUnity"
        self.output = self.root / "out"
        git_info = mock.patch.object(packager, "git_info", return_value={"commit": "a" * 40, "dirty": False})
        git_info.start()
        self.addCleanup(git_info.stop)
        self.toolchain = {"cl": "cl.exe", "dotnetSdk": "11.0.100", "ros2Root": ROS2_ROOT}

        for name in kit.REQUIRED_FILES:
            self.write(self.install / name, name)
        for package in ("std_msgs", "builtin_interfaces", "geometry_msgs", "sensor_msgs", "tf2_msgs"):
            self.write(self.install / kit.RESOURCE_INDEX / "rosidl_interfaces" / package, "msg")
        for name in (*EXCLUDED, MESSAGE_DLL, KIT_ONLY_DLL, "bin/tf2_msgs__rosidl_typesupport_c.dll", "lib/std_msgs.lib"):
            self.write(self.install / name, name)
        self.write(self.install / COMMON, assembly_bytes())
        for path in self.install.rglob("*.dll"):
            relative = path.relative_to(self.install)
            if relative.parts[0] == "bin" and path.name != pathlib.PurePath(KIT_ONLY_DLL).name:
                self.write(self.asset / "Plugins" / "Windows" / "x86_64" / path.name, path.read_bytes())
            elif relative.parts[:2] == ("lib", "dotnet"):
                self.write(self.asset / "Plugins" / path.name, path.read_bytes())
        for name in packager.LEGAL_FILES:
            self.write(self.root / "r2fu" / name, name)
        for name in kit.ROS2CS_LEGAL_FILES:
            self.write(self.root / "ros2cs" / name, name)

    @staticmethod
    def write(path: pathlib.Path, content: str | bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)

    def package(self, ros_distro="jazzy", **kwargs):
        summary = self.root / "summary.json"
        summary.write_text(json.dumps({"toolchain": self.toolchain}), encoding="utf-8-sig")
        return packager.package_asset(
            asset_dir=self.asset,
            output_dir=self.output,
            ros_distro=ros_distro,
            validation_summary_path=summary,
            ros2_for_unity_root=self.root / "r2fu",
            ros2cs_root=self.root / "ros2cs",
            kit_install_root=self.install,
            **kwargs,
        )

    def assert_rejected(self, message: str, **kwargs) -> None:
        with self.assertRaisesRegex(RuntimeError, message):
            self.package(**kwargs)
        self.assertEqual(list(self.output.iterdir()), [], "a rejected kit must not publish the runtime zip either")

    def test_kit_ships_next_to_its_runtime_zip(self):
        result = self.package(release_provenance={"releaseTag": "v9.9.9"})

        basename = "Ros2ForUnity_jazzy_typesupport_kit_windows_x86_64"
        self.assertEqual(result.kit_zip_path, self.output.resolve() / f"{basename}.zip")
        self.assertEqual(len(list(self.output.iterdir())), 6)
        digest = hashlib.sha256(result.kit_zip_path.read_bytes()).hexdigest()
        self.assertEqual((self.output / f"{basename}.sha256.txt").read_text(), f"{digest}  {basename}.zip\n")
        with zipfile.ZipFile(result.kit_zip_path) as archive:
            files = {name: hashlib.sha256(archive.read(name)).hexdigest() for name in archive.namelist()}
            inner = json.loads(archive.read(kit.MANIFEST_NAME))
        for name in (MESSAGE_DLL, KIT_ONLY_DLL, "bin/tf2_msgs__rosidl_typesupport_c.dll", *kit.LEGAL_ENTRIES):
            self.assertIn(name, files)
        self.assertFalse(set(EXCLUDED) & set(files))

        del files[kit.MANIFEST_NAME]
        self.assertEqual(inner["files"], files)
        self.assertEqual(inner["fileCount"], len(files))
        self.assertEqual(inner["packageKind"], "typesupport_kit_zip")
        self.assertEqual(inner["releaseTag"], "v9.9.9")
        self.assertEqual(inner["runtimeZip"], {"fileName": result.zip_path.name, "sha256": result.sha256})
        self.assertEqual(inner["ros2csCommon"], {"sha256": files[COMMON], "mvid": str(MVID)})
        self.assertEqual(inner["toolchain"], self.toolchain)
        self.assertNotIn("sha256", inner)
        outer = json.loads((self.output / f"{basename}.manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(outer["sha256"], digest)
        self.assertEqual({key: outer[key] for key in inner}, inner)

    def test_rejects_a_dll_that_differs_from_the_runtime_zip(self):
        self.write(self.install / MESSAGE_DLL, "another build")
        self.assert_rejected("DLL copies differ: bin/std_msgs__rosidl_typesupport_c.dll, runtime")

    def test_compares_every_copy_of_a_dll(self):
        for name in (MESSAGE_DLL, KIT_ONLY_DLL):
            with self.subTest(name):
                copy = self.install / "lib" / "site-packages" / "std_msgs" / pathlib.PurePath(name).name
                self.write(copy, "another build")
                self.assert_rejected(f"DLL copies differ: {name}, lib/site-packages/std_msgs/")
                self.write(copy, name)
                self.package()
                for path in self.output.iterdir():
                    path.unlink()

    def test_rejects_an_unexpected_kit_only_dll(self):
        self.write(self.install / "bin" / "std_msgs_extra.dll", "x")
        self.assert_rejected("DLL is not in the runtime zip: bin/std_msgs_extra.dll")

    def test_rejects_a_missing_required_file(self):
        for name in (
            "share/rosidl_generator_cs/resource/msg.cs.em",
            f"{kit.RESOURCE_INDEX}/rosidl_generator_packages/rosidl_generator_cs",
        ):
            with self.subTest(name):
                path = self.install / name
                path.unlink()
                self.assert_rejected(f"Required kit file is missing: {name}")
                self.write(path, name)

    def test_rejects_absolute_build_paths(self):
        cases = {
            "share/std_msgs/cmake/std_msgsConfig.cmake": b'set(x "R:/build/std_msgs")',
            "lib/std_msgs.lib": "C:\\ros2_test\\ros2-windows\\bin".encode("utf-16-le"),
            KIT_ONLY_DLL: b"\0D:\\work\\x.pdb\0",
            PYTHON_EXPORT: b"C:/ros2_test/ros2-windows/.pixi/envs/default/libs/python312.lib",
        }
        for name, content in cases.items():
            with self.subTest(name):
                path = self.install / name
                original = path.read_bytes() if path.exists() else b""
                self.write(path, content)
                self.assert_rejected(f"Absolute path in {name}")
                self.write(path, original)

    def test_rejects_unc_build_paths(self):
        target = "share/std_msgs/cmake/std_msgsConfig.cmake"
        original = (self.install / target).read_bytes()
        for label, content in (
            ("forward-slash", b'set(x "//buildserver/share/messages/std_msgs.lib")'),
            ("backslash", rb'set(x "\\buildserver\share\messages\std_msgs.lib")'),
            ("escaped-backslash", rb'set(x "\\\\buildserver\\share\\messages\\std_msgs.lib")'),
            ("extended-unc", rb'set(x "\\?\UNC\buildserver\share\messages\std_msgs.lib")'),
        ):
            with self.subTest(label):
                self.write(self.install / target, content)
                self.assert_rejected(f"Absolute path in {target}")
                self.write(self.install / target, original)

    def test_accepts_paths_fixed_by_the_runtime_zip_and_escaped_text(self):
        for path in (self.install / MESSAGE_DLL, self.asset / "Plugins" / "Windows" / "x86_64" / MESSAGE_DLL[4:]):
            self.write(path, "R:\\build\\std_msgs\\x.cpp")
        self.write(
            self.install / "include" / "std_msgs" / "x.hpp",
            'out << "k:\\n"; // https://example.com/a // comment ///doc/path \\\\.ep\\\\..*$ "\\\\xe3\\\\x83\\\\x8f"',
        )
        self.package()

    def test_humble_python_exports_may_name_the_ros2_root(self):
        export = self.install / PYTHON_EXPORT
        self.write(
            export,
            '"C:\\\\ros2_test\\\\ros2-windows\\\\.pixi\\\\envs\\\\x";C:/ros2_test/ros2-windows/.pixi/envs/libs/python310.lib;y',
        )
        self.package(ros_distro="humble")
        for path in self.output.iterdir():
            path.unlink()
        self.write(export, "C:/ros2_test/ros2-windows/.pixi/envs/python310.lib;R:/build/x.lib")
        self.assert_rejected(f"Absolute path in {PYTHON_EXPORT}: R:/build/x.lib", ros_distro="humble")

    def test_rejects_an_excluded_package(self):
        packages = kit.kit_packages(self.install) | {"ros2cs_core", "tf2_ros"}
        with mock.patch.object(kit, "kit_packages", return_value=packages):
            self.assert_rejected("Excluded content in the kit: lib/dotnet/ros2cs_core.dll")

    def test_rejects_a_missing_ros2cs_licence(self):
        (self.root / "ros2cs" / "NOTICE").unlink()
        self.assert_rejected("Licence file is missing: ros2cs/NOTICE")

    def test_requires_the_recorded_toolchain(self):
        del self.toolchain["dotnetSdk"]
        self.assert_rejected("does not record dotnetSdk")

    def test_rejected_kit_keeps_the_previous_outputs(self):
        self.package()
        previous = {path: path.read_bytes() for path in self.output.iterdir()}
        self.write(self.install / MESSAGE_DLL, "another build")
        with self.assertRaisesRegex(RuntimeError, "DLL copies differ"):
            self.package()
        self.assertEqual({path: path.read_bytes() for path in self.output.iterdir()}, previous)


if __name__ == "__main__":
    unittest.main()
