#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Asset constants, safe filesystem scanning, hashing, and counters for Windows ZIP packaging."""

from __future__ import annotations

import json
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r2fu_zip import (  # noqa: E402
    ASSET_ROOT,
    STREAMING_ASSET_INDEXES,
    iter_asset_files,
    open_package_file,
    package_entry_status,
    package_root,
    sha256_file,
    windows_open_path,
)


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


def backup_existing_outputs(existing: list[pathlib.Path], backup_dir: pathlib.Path) -> None:
    backup_dir.mkdir(parents=True, exist_ok=False)
    for path in existing:
        shutil.move(str(path), str(backup_dir / path.name))


def validation_toolchain(summary_path: pathlib.Path | None) -> dict[str, object] | None:
    """Return the toolchain recorded by the validation run that built the asset."""
    if summary_path is None or not summary_path.exists():
        return None
    return json.loads(summary_path.read_text(encoding="utf-8-sig")).get("toolchain")


