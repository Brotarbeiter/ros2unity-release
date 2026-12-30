#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Asset constants, safe filesystem scanning, hashing, and counters for Windows ZIP packaging."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import hashlib
import os
import pathlib
import stat
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r2fu_zip import ASSET_ROOT, STREAMING_ASSET_INDEXES  # noqa: E402

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    final_path_by_handle = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    final_path_by_handle.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    final_path_by_handle.restype = wintypes.DWORD


FORBIDDEN_ENTRY_TOKENS = (
    "ros2cs_abi_test_interfaces",
)
# Taken from the ROS2 For Unity checkout root, as create_unity_package does for unitypackages.
LEGAL_FILES = ("LICENSE.AL2", "NOTICE", "THIRD_PARTY_NOTICES.md")
# A release zip carries one R2FU identity file and three deployed ros2cs copies.
ROS2_FOR_UNITY_METADATA_PATH = pathlib.PurePosixPath("metadata_ros2_for_unity.xml")
ROS2CS_METADATA_PATHS = [
    pathlib.PurePosixPath("metadata_ros2cs.xml"),
    pathlib.PurePosixPath("Plugins/metadata_ros2cs.xml"),
    pathlib.PurePosixPath("Plugins/Windows/x86_64/metadata_ros2cs.xml"),
]

COMMON_REQUIRED_FILES = [
    "Plugins/ros2cs_common.dll",
    "Plugins/ros2cs_core.dll",
    "Plugins/composition_interfaces_assembly.dll",
    "Plugins/lifecycle_msgs_assembly.dll",
    "Plugins/statistics_msgs_assembly.dll",
    "Plugins/stereo_msgs_assembly.dll",
    "Plugins/Windows/x86_64/static_transform_broadcaster_node.dll",
    "Plugins/Windows/x86_64/tf2.dll",
    "Plugins/Windows/x86_64/tf2_ros.dll",
    "Plugins/Windows/x86_64/metadata_ros2cs.xml",
    "Plugins/Windows/x86_64/class_loader.dll",
    "Plugins/Windows/x86_64/rcl.dll",
    "Plugins/Windows/x86_64/rcutils.dll",
    "Plugins/Windows/x86_64/rmw_implementation.dll",
    "Plugins/Windows/x86_64/yaml.dll",
    "Plugins/Windows/x86_64/yaml-cpp.dll",
    "Plugins/Windows/x86_64/spdlog.dll",
    "Plugins/Windows/x86_64/share/ament_index/resource_index/packages/rmw_implementation",
    "Plugins/Windows/x86_64/share/ament_index/resource_index/rmw_typesupport/rmw_fastrtps_cpp",
    *STREAMING_ASSET_INDEXES,
]

# Managed ros2cs assemblies are copied into the Unity asset tree. Record the common
# assembly's bytes so release publication can prove the ZIP contains that exact staged DLL.
RUNTIME_BINARY_IDENTITY_PATHS = (
    "Plugins/ros2cs_common.dll",
)
JAZZY_REQUIRED_FILES = [
    "Plugins/Windows/x86_64/fmt.dll",
    "Plugins/Windows/x86_64/fastrtps-2.14.dll",
    "Plugins/Windows/x86_64/libssl-3-x64.dll",
    "Plugins/Windows/x86_64/libcrypto-3-x64.dll",
    "Plugins/Windows/x86_64/rcl_logging_spdlog.dll",
    "Plugins/type_description_interfaces_assembly.dll",
]
HUMBLE_REQUIRED_FILES = [
    "Plugins/actionlib_msgs_assembly.dll",
    "Plugins/Windows/x86_64/fastrtps-2.6.dll",
    "Plugins/Windows/x86_64/libssl-1_1-x64.dll",
    "Plugins/Windows/x86_64/libcrypto-1_1-x64.dll",
    "Plugins/Windows/x86_64/rcl_logging_spdlog.dll",
]
LYRICAL_REQUIRED_FILES = [
    "Plugins/Windows/x86_64/fmt.dll",
    "Plugins/Windows/x86_64/fastdds-3.6.dll",
    "Plugins/Windows/x86_64/libssl-3-x64.dll",
    "Plugins/Windows/x86_64/libcrypto-3-x64.dll",
    "Plugins/Windows/x86_64/rcl_logging_implementation.dll",
    "Plugins/Windows/x86_64/rosidl_buffer_backend_registry.dll",
    "Plugins/Windows/x86_64/rosidl_dynamic_typesupport_fastrtps.dll",
    "Plugins/type_description_interfaces_assembly.dll",
    "Plugins/Windows/x86_64/share/ament_index/resource_index/packages/rosidl_buffer_backend",
    "Plugins/Windows/x86_64/share/ament_index/resource_index/packages/rosidl_dynamic_typesupport_fastrtps",
    "StreamingAssets/Ros2ForUnity/share/ament_index/resource_index/packages/rosidl_buffer_backend",
    "StreamingAssets/Ros2ForUnity/share/ament_index/resource_index/packages/rosidl_dynamic_typesupport_fastrtps",
    # rmw_zenoh_cpp runtime (Lyrical only). FastRTPS stays the default RMW; zenoh is purely
    # additive and selectable at init via RMW_IMPLEMENTATION=rmw_zenoh_cpp. The two DLLs come
    # from the ros2cs standalone deploy; the rmw_typesupport ament entry must be present for the
    # rmw_implementation shim to discover zenoh at runtime. If the build fails on the ament
    # entries, the ros2-for-unity asset share-tree copy must be extended to include rmw_zenoh_cpp.
    "Plugins/Windows/x86_64/rmw_zenoh_cpp.dll",
    "Plugins/Windows/x86_64/zenohc.dll",
    "Plugins/Windows/x86_64/share/ament_index/resource_index/rmw_typesupport/rmw_zenoh_cpp",
    "StreamingAssets/Ros2ForUnity/share/ament_index/resource_index/rmw_typesupport/rmw_zenoh_cpp",
    "Plugins/Windows/x86_64/share/rmw_zenoh_cpp/config/DEFAULT_RMW_ZENOH_SESSION_CONFIG.json5",
    "Plugins/Windows/x86_64/share/rmw_zenoh_cpp/config/DEFAULT_RMW_ZENOH_ROUTER_CONFIG.json5",
    "StreamingAssets/Ros2ForUnity/share/rmw_zenoh_cpp/config/DEFAULT_RMW_ZENOH_SESSION_CONFIG.json5",
    "StreamingAssets/Ros2ForUnity/share/rmw_zenoh_cpp/config/DEFAULT_RMW_ZENOH_ROUTER_CONFIG.json5",
]



def iter_package_files(asset_dir: pathlib.Path) -> list[pathlib.Path]:
    files = iter_asset_files(asset_dir)
    streaming_assets = asset_dir.parent / "StreamingAssets"
    try:
        streaming_assets.lstat()
    except FileNotFoundError:
        return files
    return files + iter_asset_files(streaming_assets)


def iter_asset_files(asset_dir: pathlib.Path) -> list[pathlib.Path]:
    files = []
    directories = [asset_dir]
    while directories:
        directory = directories.pop()
        if not stat.S_ISDIR(package_entry_status(directory).st_mode):
            raise RuntimeError(f"Expected a package directory: {directory}")
        for entry in directory.iterdir():
            mode = package_entry_status(entry).st_mode
            if stat.S_ISDIR(mode):
                directories.append(entry)
            else:
                files.append(entry)
    return sorted(files)


def package_entry_status(path: pathlib.Path) -> os.stat_result:
    status = path.lstat()
    attributes = getattr(status, "st_file_attributes", 0)
    if stat.S_ISLNK(status.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError(f"Linked package entry: {path}")
    if stat.S_ISREG(status.st_mode):
        if status.st_nlink > 1:
            raise RuntimeError(f"Hard-linked package entry: {path}")
    elif not stat.S_ISDIR(status.st_mode):
        raise RuntimeError(f"Unsupported package entry type: {path}")
    return status


def package_root(path: pathlib.Path) -> pathlib.Path:
    path = pathlib.Path(os.path.abspath(path))
    for directory in (*reversed(path.parents), path):
        if not stat.S_ISDIR(package_entry_status(directory).st_mode):
            raise RuntimeError(f"Expected a package directory: {directory}")
    return path


def windows_open_path(stream) -> pathlib.Path:
    buffer = ctypes.create_unicode_buffer(32768)
    length = final_path_by_handle(msvcrt.get_osfhandle(stream.fileno()), buffer, len(buffer), 0)
    if not 0 < length < len(buffer):
        raise ctypes.WinError(ctypes.get_last_error())
    name = buffer.value
    if name.startswith("\\\\?\\UNC\\"):
        name = "\\\\" + name[8:]
    return pathlib.Path(name.removeprefix("\\\\?\\"))


@contextmanager
def open_package_file(path: pathlib.Path):
    before = package_entry_status(path)
    if not stat.S_ISREG(before.st_mode):
        raise RuntimeError(f"Expected a regular package file: {path}")
    with ExitStack() as handles:
        if os.name == "nt":
            stream = handles.enter_context(path.open("rb"))
            if windows_open_path(stream) != path:
                raise RuntimeError(f"Package file resolves to another path: {path}")
        else:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directory_fd = os.open(path.anchor, flags)
            handles.callback(os.close, directory_fd)
            for part in path.parts[1:-1]:
                directory_fd = os.open(part, flags, dir_fd=directory_fd)
                handles.callback(os.close, directory_fd)
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
            stream = handles.enter_context(os.fdopen(fd, "rb"))
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(before, opened) or not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            raise RuntimeError(f"Package file changed while opening it: {path}")
        yield stream


def relative_zip_name(asset_dir: pathlib.Path, file_path: pathlib.Path) -> str:
    if file_path == asset_dir or asset_dir in file_path.parents:
        relative = file_path.relative_to(asset_dir).as_posix()
        return f"{ASSET_ROOT}/{relative}"

    streaming_assets = asset_dir.parent / "StreamingAssets"
    relative = file_path.relative_to(streaming_assets).as_posix()
    return f"StreamingAssets/{relative}"


def legal_files(ros2_for_unity_root: pathlib.Path) -> list[pathlib.Path]:
    paths = [ros2_for_unity_root / name for name in LEGAL_FILES]
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        raise FileNotFoundError("ROS2 For Unity licence files not found: " + ", ".join(missing))
    return paths



def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()



def count_managed_plugins(files: list[pathlib.Path], asset_dir: pathlib.Path) -> int:
    plugin_root = asset_dir / "Plugins"
    return sum(
        1
        for path in files
        if path.suffix.lower() == ".dll"
        and plugin_root in path.parents
        and "Windows" not in path.relative_to(plugin_root).parts
    )


def count_native_plugins(files: list[pathlib.Path], asset_dir: pathlib.Path) -> int:
    native_root = asset_dir / "Plugins" / "Windows" / "x86_64"
    return sum(1 for path in files if native_root in path.parents)


def count_resource_index_files(files: list[pathlib.Path], asset_dir: pathlib.Path) -> int:
    return sum(
        1
        for path in files
        if "share" in path.relative_to(asset_dir).parts
        and "ament_index" in path.relative_to(asset_dir).parts
        and "resource_index" in path.relative_to(asset_dir).parts
    )


def count_metadata_files(files: list[pathlib.Path]) -> int:
    return sum(1 for path in files if path.name.startswith("metadata_") and path.suffix.lower() == ".xml")


