#!/usr/bin/env python3
"""Prepare a clean ROS 2 Lyrical / R2FU build environment on Windows."""

from __future__ import annotations

from pathlib import Path
import os
import subprocess
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _ros2_env_common import (  # noqa: E402
    DEFAULT_CMAKE_GENERATOR,
    DEFAULT_TEMP_ROOT_NAME,
    ROS_DISCOVERY_PASSTHROUGH,
    VS_VERSIONS,
    build_environment as _build_environment,
    call_batch_and_capture_env,
    collect_ros_discovery_overrides,
    drop_env,
    get_env,
    is_contaminating_path_entry,
    merge_clean_path,
    parse_args as _parse_args,
    parse_cmd_set_output,
    pin_ros_environment as _pin_ros_environment,
    require_existing_path,
    resolve_command,
    resolve_vs_dev_cmd,
    run_distro_env,
    set_env,
    validate_python,
    workspace_root,
)

ROS_DISTRO = "lyrical"
DISPLAY_NAME = "Lyrical"
DEFAULT_ROS2_ROOT = workspace_root() / "ros2-windows" / "ros2_lyrical"
DEFAULT_TEMP_ROOT = workspace_root() / DEFAULT_TEMP_ROOT_NAME


def pin_ros_environment(env, ros2_root, pixi_root, python, temp_root, ros_discovery_overrides) -> None:
    _pin_ros_environment(env, ROS_DISTRO, ros2_root, pixi_root, python, temp_root, ros_discovery_overrides)


def build_environment(args):
    return _build_environment(args, ROS_DISTRO)


def parse_args(argv: list[str]):
    return _parse_args(
        argv,
        default_ros2_root=DEFAULT_ROS2_ROOT,
        default_temp_root=DEFAULT_TEMP_ROOT,
        description=f"Run commands inside a clean ROS 2 {DISPLAY_NAME} / R2FU Windows environment.",
    )


def main(argv: list[str]) -> int:
    return run_distro_env(
        argv,
        ros_distro=ROS_DISTRO,
        display_name=DISPLAY_NAME,
        default_ros2_root=DEFAULT_ROS2_ROOT,
        default_temp_root=DEFAULT_TEMP_ROOT,
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
