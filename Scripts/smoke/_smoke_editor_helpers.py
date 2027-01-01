#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Unity Editor discovery, project preparation, and environment helpers for Player smoke."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from r2fu_zip import checked_zip, extract_members, read_metadata  # noqa: E402
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from _smoke_probe_templates import (  # noqa: E402
    write_linux_il2cpp_manifest,
    write_project_version,
    write_smoke_sources,
)

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
SANITIZED_ROS_ENV_KEYS = (
    "ROS_DISTRO",
    "AMENT_PREFIX_PATH",
    "COLCON_PREFIX_PATH",
    "PYTHONPATH",
    "CYCLONEDDS_URI",
)


def unity_version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


PLAYBACK_ENGINES = {"windows": "windowsstandalonesupport", "linux": "LinuxStandaloneSupport"}
# LINUX_IL2CPP_PACKAGES are verified with this Editor line only.
LINUX_IL2CPP_EDITOR_PREFIX = "6000.3."


def editor_version(unity: Path) -> str:
    return unity.parts[-3] if len(unity.parts) >= 3 else ""


def find_unity_editor(
    target: str = "windows",
    scripting_backend: str = "mono",
    hub_root: Path = Path(r"C:\Program Files\Unity\Hub\Editor"),
) -> Path:
    """Return the newest Unity 6 Editor (falling back to older majors) with the target and backend modules.

    Linux IL2CPP only picks Editors that match LINUX_IL2CPP_PACKAGES.
    """
    candidates: list[Path] = []
    if hub_root.exists():
        for unity in hub_root.glob("*/Editor/Unity.exe"):
            engine = unity.parent / "Data" / "PlaybackEngines" / PLAYBACK_ENGINES[target]
            if not (engine / "Variations" / scripting_backend).is_dir():
                continue
            if target == "linux" and scripting_backend == "il2cpp" and not editor_version(unity).startswith(
                LINUX_IL2CPP_EDITOR_PREFIX
            ):
                continue
            candidates.append(unity)

    def sort_key(path: Path) -> tuple[int, tuple[int, ...]]:
        version = editor_version(path)
        preferred = 1 if version.startswith("6000.") else 0
        return (preferred, unity_version_key(version))

    candidates.sort(key=sort_key, reverse=True)
    if not candidates:
        verified = ""
        if target == "linux" and scripting_backend == "il2cpp":
            verified = f" from the verified {LINUX_IL2CPP_EDITOR_PREFIX}x line"
        raise FileNotFoundError(
            f"No Unity Editor with {target} {scripting_backend} build support{verified} was found. "
            "Pass --unity-editor or install the module through Unity Hub."
        )
    return candidates[0]


def require_file(path: Path, label: str) -> Path:
    full = path.resolve()
    if not full.is_file():
        raise FileNotFoundError(f"{label} not found: {full}")
    return full


def require_dir(path: Path, label: str) -> Path:
    full = path.resolve()
    if not full.is_dir():
        raise FileNotFoundError(f"{label} not found: {full}")
    return full


def artifact_r2fu_commit(artifact_zip: Path) -> str:
    metadata_name = "Ros2ForUnity/metadata_ros2_for_unity.xml"
    try:
        with checked_zip(artifact_zip) as (archive, members):
            metadata = read_metadata(archive, members[metadata_name])
    except (OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as error:
        raise RuntimeError(f"Cannot read R2FU provenance from {artifact_zip}: {error}") from error
    commit = metadata.findtext("version/sha", default="").strip()
    if not commit:
        raise RuntimeError(f"R2FU metadata has no source commit: {artifact_zip}")
    return commit


def unity_version(unity_editor: Path) -> str:
    parts = unity_editor.parts
    return parts[-3] if len(parts) >= 3 else "unknown"


def wsl2_ros_available(wsl_distro: str, ros_distro: str) -> bool:
    ros_setup = shlex.quote(f"/opt/ros/{ros_distro}/setup.bash")
    command = f"if [ -f {ros_setup} ]; then source {ros_setup}; fi; command -v ros2"
    try:
        result = subprocess.run(
            ["wsl.exe", "-d", wsl_distro, "-e", "bash", "-lc", command],
            cwd=str(WORKSPACE_ROOT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def ensure_under(path: Path, root: Path, label: str) -> Path:
    full = path.resolve()
    root_full = root.resolve()
    if full != root_full and root_full not in full.parents:
        raise ValueError(f"{label} must stay under {root_full}. Got {full}")
    return full



def sanitized_unity_env() -> tuple[dict[str, str], dict[str, str | None]]:
    env = os.environ.copy()
    removed: dict[str, str | None] = {}
    for key in SANITIZED_ROS_ENV_KEYS:
        removed[key] = env.pop(key, None)
    return env, removed


def assert_artifact_supports_rmw(artifact_zip: Path, target: str, rmw_implementation: str | None) -> None:
    if rmw_implementation != "rmw_cyclonedds_cpp":
        return
    if target == "linux":
        plugin_prefix = "Ros2ForUnity/Plugins/Linux/x86_64/"
        required_libs = (f"{plugin_prefix}libddsc.so", f"{plugin_prefix}librmw_cyclonedds_cpp.so")
    else:
        plugin_prefix = "Ros2ForUnity/Plugins/Windows/x86_64/"
        required_libs = (f"{plugin_prefix}ddsc.dll", f"{plugin_prefix}rmw_cyclonedds_cpp.dll")
    index_suffixes = (
        "ament_index/resource_index/packages/rmw_cyclonedds_cpp",
        "ament_index/resource_index/rmw_typesupport/rmw_cyclonedds_cpp",
    )
    with checked_zip(artifact_zip) as (_archive, members):
        names = set(members)
    missing = [name for name in required_libs if name not in names]
    # Match ROS2ForUnity.SetStandalonePrefixPath(): StreamingAssets/Ros2ForUnity/share
    # wins whenever present; Plugins/<OS>/x86_64/share is only used as a fallback.
    streaming_share = "StreamingAssets/Ros2ForUnity/share/"
    plugin_share = f"{plugin_prefix}share/"
    selected_share = streaming_share if any(name.startswith(streaming_share) for name in names) else plugin_share
    for suffix in index_suffixes:
        expected = f"{selected_share}{suffix}"
        if expected not in names:
            missing.append(expected)
    if missing:
        raise RuntimeError(
            f"Artifact {artifact_zip} is missing required rmw_cyclonedds_cpp entries: {', '.join(missing)}"
        )


def sanitized_echo_env(base_env: dict[str, str], rmw: str | None) -> dict[str, str]:
    env = dict(base_env)
    env.pop("CYCLONEDDS_URI", None)
    return env_with_rmw(env, rmw)


def env_with_rmw(env: dict[str, str], rmw: str | None) -> dict[str, str]:
    if not rmw:
        return env
    env = dict(env)
    env["RMW_IMPLEMENTATION"] = rmw
    if rmw == "rmw_zenoh_cpp":
        # Retry the router-connect check at session init so a slightly-late router start
        # does not strand the session outside the router network (default is 1 attempt).
        env.setdefault("ZENOH_ROUTER_CHECK_ATTEMPTS", "10")
    return env


def path_evidence(env: dict[str, str], ros_distro: str) -> dict[str, list[str]]:
    path_entries = env.get("PATH", "").split(os.pathsep)
    ros_entries = [
        entry
        for entry in path_entries
        if "ros2" in entry.lower() or ros_distro.lower() in entry.lower()
    ]
    return {"rosLikePathEntries": ros_entries}


def unzip_artifact(artifact_zip: Path, project_root: Path, target: str) -> Path:
    assets_root = project_root / "Assets"
    with checked_zip(artifact_zip) as (archive, members):
        extract_members(archive, members, assets_root)
    package_root = assets_root / "Ros2ForUnity"
    require_dir(package_root, "Extracted Ros2ForUnity package")
    require_file(package_root / "Plugins" / "ros2cs_core.dll", "ros2cs_core.dll")
    require_file(package_root / "Plugins" / "std_msgs_assembly.dll", "std_msgs_assembly.dll")
    platform_plugins = package_root / "Plugins" / ("Linux" if target == "linux" else "Windows") / "x86_64"
    if target == "linux":
        if not any(path.is_file() and path.name.startswith("librcl.so") for path in platform_plugins.glob("librcl.so*")):
            raise FileNotFoundError(f"librcl.so not found under {platform_plugins}")
    else:
        require_file(platform_plugins / "rcl.dll", "rcl.dll")
    return package_root



def prepare_project(
    run_root: Path, artifact_zip: Path, target: str, topic: str, message: str, scripting_backend: str = "mono"
) -> Path:
    project_root = run_root / "UnityProject"
    project_root.mkdir(parents=True, exist_ok=True)
    (project_root / "Assets").mkdir(exist_ok=True)
    (project_root / "Packages").mkdir(exist_ok=True)
    if target == "linux" and scripting_backend == "il2cpp":
        write_linux_il2cpp_manifest(project_root)
    write_project_version(project_root)
    unzip_artifact(artifact_zip, project_root, target)
    write_smoke_sources(project_root, topic, message)
    return project_root


def wait_for_marker(log_path: Path, marker: str, timeout_seconds: int) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if log_path.exists():
            text = log_path.read_text(encoding="utf-8", errors="replace")
            if marker in text:
                return True
        time.sleep(0.5)
    return False




DEFAULT_ARTIFACT_ZIP = (
    WORKSPACE_ROOT
    / "artifacts"
    / "ros2-for-unity"
    / "jazzy"
    / "windows_x86_64"
    / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
)
DEFAULT_SCRATCH_ROOT = WORKSPACE_ROOT / ".build" / "r2fu-player-smoke"
DEFAULT_ENTER_JAZZY = WORKSPACE_ROOT / "Scripts" / "env" / "Enter-Ros2JazzyEnv.py"
DEFAULT_ENTER_HUMBLE = WORKSPACE_ROOT / "Scripts" / "env" / "Enter-Ros2HumbleEnv.py"
DEFAULT_ENTER_LYRICAL = WORKSPACE_ROOT / "Scripts" / "env" / "Enter-Ros2LyricalEnv.py"
DEFAULT_HUMBLE_ROOT = WORKSPACE_ROOT / "ros2-windows" / "ros2_humble"
DEFAULT_JAZZY_ROOT = WORKSPACE_ROOT / "ros2-windows" / "ros2_jazzy"
DEFAULT_LYRICAL_ROOT = WORKSPACE_ROOT / "ros2-windows" / "ros2_lyrical"
DEFAULT_ROS2_PYTHON = DEFAULT_JAZZY_ROOT / ".pixi" / "envs" / "default" / "python.exe"
DEFAULT_ROS2_SCRIPT = DEFAULT_JAZZY_ROOT / "Scripts" / "ros2-script.py"
DEFAULT_WSL2_DISTRO = "Ubuntu"
DEFAULT_ROS_DOMAIN_ID = 0

DISTRO_DEFAULTS = {
    "humble": {
        "artifact_zip": WORKSPACE_ROOT
        / "artifacts"
        / "ros2-for-unity"
        / "humble"
        / "windows_x86_64"
        / "Ros2ForUnity_humble_standalone_windows_x86_64.zip",
        "enter_env": DEFAULT_ENTER_HUMBLE,
        "ros2_python": DEFAULT_HUMBLE_ROOT / ".pixi" / "envs" / "default" / "python.exe",
        "ros2_script": DEFAULT_HUMBLE_ROOT / "Scripts" / "ros2-script.py",
        "verdict": "R2FU_HUMBLE_PLAYER_SMOKE_EXTERNAL_ECHO_PASS",
        "linux_artifact_zip": WORKSPACE_ROOT
        / "artifacts"
        / "ros2-for-unity"
        / "humble"
        / "ubuntu_wsl2_x86_64"
        / "Ros2ForUnity_humble_standalone_ubuntu_wsl2_x86_64.zip",
    },
    "jazzy": {
        "artifact_zip": DEFAULT_ARTIFACT_ZIP,
        "enter_env": DEFAULT_ENTER_JAZZY,
        "ros2_python": DEFAULT_ROS2_PYTHON,
        "ros2_script": DEFAULT_ROS2_SCRIPT,
        "verdict": "R2FU_PLAYER_SMOKE_EXTERNAL_ECHO_PASS",
        "linux_artifact_zip": WORKSPACE_ROOT
        / "artifacts"
        / "ros2-for-unity"
        / "jazzy"
        / "ubuntu_wsl2_x86_64"
        / "Ros2ForUnity_jazzy_standalone_ubuntu_wsl2_x86_64.zip",
    },
    "lyrical": {
        "artifact_zip": WORKSPACE_ROOT
        / "artifacts"
        / "ros2-for-unity"
        / "lyrical"
        / "windows_x86_64"
        / "Ros2ForUnity_lyrical_standalone_windows_x86_64.zip",
        "enter_env": DEFAULT_ENTER_LYRICAL,
        "ros2_python": DEFAULT_LYRICAL_ROOT / ".pixi" / "envs" / "default" / "python.exe",
        "ros2_script": DEFAULT_LYRICAL_ROOT / "Scripts" / "ros2-script.py",
        "verdict": "R2FU_LYRICAL_PLAYER_SMOKE_EXTERNAL_ECHO_PASS",
        "linux_artifact_zip": WORKSPACE_ROOT
        / "artifacts"
        / "ros2-for-unity"
        / "lyrical"
        / "ubuntu_wsl2_x86_64"
        / "Ros2ForUnity_lyrical_standalone_ubuntu_wsl2_x86_64.zip",
    },
}

