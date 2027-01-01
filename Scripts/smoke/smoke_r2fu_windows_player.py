#!/usr/bin/env python3
"""Build and run a Ros2ForUnity Windows Player smoke from a release ZIP.

This script intentionally generates a disposable Unity project under a scratch
directory. It does not modify the production artifact or require the Unity
Player to be launched from a ROS-sourced shell.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Iterable
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from r2fu_zip import checked_zip, extract_members, file_blocks, read_metadata


if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from _smoke_probe_templates import (  # noqa: E402
    DEFAULT_UNITY_MODULES,
    EXIT_FAILURE,
    EXIT_SUCCESS,
    EXIT_UNVERIFIED,
    LINUX_IL2CPP_PACKAGES,
    MARKER_EDITOR_LOAD,
    MARKER_EXTERNAL_ECHO,
    MARKER_INTERNAL_PUBSUB,
    MARKER_PLAYER_BUILD,
    MARKER_PLAYER_RUN,
    MARKER_SAME_PROCESS_LIFECYCLE,
    PLAYER_LOG_FORBIDDEN_PATTERNS,
    assert_no_native_load_errors,
    find_native_load_errors,
    write_linux_il2cpp_manifest,
    write_project_version,
    write_smoke_sources,
)
from _smoke_editor_helpers import (  # noqa: E402
    LINUX_IL2CPP_EDITOR_PREFIX,
    PLAYBACK_ENGINES,
    SANITIZED_ROS_ENV_KEYS,
    WORKSPACE_ROOT,
    artifact_r2fu_commit,
    assert_artifact_supports_rmw,
    editor_version,
    ensure_under,
    env_with_rmw,
    find_unity_editor,
    path_evidence,
    prepare_project,
    require_dir,
    require_file,
    sanitized_echo_env,
    sanitized_unity_env,
    unity_version,
    unity_version_key,
    unzip_artifact,
    wait_for_marker,
    wsl2_ros_available,
)
import _smoke_process_runners  # noqa: E402
from _smoke_process_runners import (  # noqa: E402
    build_linux_echo_command,
    build_linux_player_command,
    kill_process_tree,
    launch_linux_player,
    launch_player,
    launch_zenoh_router,
    run_bounded_to_file,
    run_external_echo,
    run_logged,
    stop_linux_process,
)


def require_success_exit_code(returncode: int, label: str) -> None:
    if returncode != EXIT_SUCCESS:
        raise RuntimeError(f"{label} failed with exit code {returncode}")


WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
from _smoke_editor_helpers import (  # noqa: E402
    DEFAULT_ARTIFACT_ZIP,
    DEFAULT_ENTER_HUMBLE,
    DEFAULT_ENTER_JAZZY,
    DEFAULT_ENTER_LYRICAL,
    DEFAULT_HUMBLE_ROOT,
    DEFAULT_JAZZY_ROOT,
    DEFAULT_LYRICAL_ROOT,
    DEFAULT_ROS2_PYTHON,
    DEFAULT_ROS2_SCRIPT,
    DEFAULT_ROS_DOMAIN_ID,
    DEFAULT_SCRATCH_ROOT,
    DEFAULT_WSL2_DISTRO,
    DISTRO_DEFAULTS,
)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate a Ros2ForUnity Windows ZIP in a generated Unity Player."
    )
    parser.add_argument("--ros-distro", choices=sorted(DISTRO_DEFAULTS), default="jazzy")
    parser.add_argument("--artifact-zip", type=Path, default=None)
    parser.add_argument("--unity-editor", type=Path, default=None)
    parser.add_argument("--scratch-root", type=Path, default=DEFAULT_SCRATCH_ROOT)
    parser.add_argument("--timeout-seconds", type=int, default=120)
    parser.add_argument("--target", choices=("windows", "linux"), default="windows")
    parser.add_argument("--no-upm", action="store_true", help="Disable Unity Package Manager for the build.")
    parser.add_argument("--wsl2-distro", default=None, help="WSL2 distro used for a Linux Player run.")
    parser.add_argument(
        "--ros-domain-id",
        type=int,
        default=DEFAULT_ROS_DOMAIN_ID,
        help="ROS domain used by the Linux Player and external ROS CLI (default 0).",
    )
    parser.add_argument("--enter-jazzy", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--enter-env", type=Path, default=None)
    parser.add_argument("--ros2-python", type=Path, default=None)
    parser.add_argument("--ros2-script", type=Path, default=None)
    parser.add_argument("--no-clean", action="store_true", help="Keep any previous run directory.")
    parser.add_argument(
        "--rmw-implementation",
        default=None,
        help="RMW to select for the player and external echo (e.g. rmw_cyclonedds_cpp, rmw_zenoh_cpp). "
        "Unset keeps the artifact default (FastRTPS).",
    )
    parser.add_argument(
        "--zenoh-router",
        type=Path,
        default=None,
        help="Path to rmw_zenohd.exe. When set with --rmw-implementation rmw_zenoh_cpp, the "
        "Zenoh router is started for the run (listens on localhost:7447 by default).",
    )
    parser.add_argument(
        "--scripting-backend",
        choices=("mono", "il2cpp"),
        default="mono",
        help="Unity scripting backend for the player build (default mono).",
    )
    args = parser.parse_args(argv)
    defaults = DISTRO_DEFAULTS[args.ros_distro]
    args.artifact_zip = args.artifact_zip or defaults[
        "linux_artifact_zip" if args.target == "linux" else "artifact_zip"
    ]
    args.enter_env = args.enter_env or args.enter_jazzy or defaults["enter_env"]
    args.ros2_python = args.ros2_python or defaults["ros2_python"]
    args.ros2_script = args.ros2_script or defaults["ros2_script"]
    args.success_verdict = defaults["verdict"]
    args.wsl2_distro = args.wsl2_distro or DEFAULT_WSL2_DISTRO
    return args



def write_summary(path: Path, summary: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2), encoding="utf-8")


def collect_markers(paths: Iterable[Path]) -> dict[str, bool]:
    text = ""
    for path in paths:
        if path.exists():
            text += path.read_text(encoding="utf-8", errors="replace")
    return {
        MARKER_EDITOR_LOAD: MARKER_EDITOR_LOAD in text,
        MARKER_PLAYER_BUILD: MARKER_PLAYER_BUILD in text,
        MARKER_PLAYER_RUN: MARKER_PLAYER_RUN in text,
        MARKER_SAME_PROCESS_LIFECYCLE: MARKER_SAME_PROCESS_LIFECYCLE in text,
        MARKER_INTERNAL_PUBSUB: MARKER_INTERNAL_PUBSUB in text,
        MARKER_EXTERNAL_ECHO: MARKER_EXTERNAL_ECHO in text,
    }


def main() -> int:
    args = parse_args()
    artifact_zip = require_file(args.artifact_zip, "Artifact ZIP")
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix=".r2fu-smoke-") as directory:
        snapshot = Path(directory) / artifact_zip.name
        digest = hashlib.sha256()
        with snapshot.open("xb") as output:
            for block in file_blocks(artifact_zip):
                digest.update(block)
                output.write(block)
        return run_smoke(args, snapshot, artifact_zip, digest.hexdigest())


def run_smoke(args: argparse.Namespace, artifact_zip: Path, input_zip: Path, zip_sha256: str) -> int:
    assert_artifact_supports_rmw(artifact_zip, args.target, args.rmw_implementation)
    unity_editor = (
        require_file(args.unity_editor, "Unity Editor")
        if args.unity_editor
        else find_unity_editor(args.target, args.scripting_backend)
    )
    linux_il2cpp = args.target == "linux" and args.scripting_backend == "il2cpp"
    if linux_il2cpp and not editor_version(unity_editor).startswith(LINUX_IL2CPP_EDITOR_PREFIX):
        print(
            f"warning: {unity_editor} is not a {LINUX_IL2CPP_EDITOR_PREFIX}x Editor; the Linux IL2CPP packages "
            f"{LINUX_IL2CPP_PACKAGES} are only verified with that line.",
            file=sys.stderr,
        )
    scratch_root = ensure_under(args.scratch_root, WORKSPACE_ROOT, "scratch root")
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_root = scratch_root / run_id

    if run_root.exists() and not args.no_clean:
        shutil.rmtree(run_root)
    run_root.mkdir(parents=True, exist_ok=True)
    logs_root = run_root / "logs"
    logs_root.mkdir(parents=True, exist_ok=True)

    topic = f"/r2fu_player_smoke_{run_id.replace('-', '_')}"
    payload = f"r2fu-player-smoke-{run_id}"
    unity_env, removed_env = sanitized_unity_env()
    summary: dict = {
        "runId": run_id,
        "rosDistro": args.ros_distro,
        "artifactZip": str(input_zip),
        "zipSha256": zip_sha256,
        "r2fuCommit": artifact_r2fu_commit(artifact_zip),
        "unityEditor": str(unity_editor),
        "unityVersion": unity_version(unity_editor),
        "target": args.target,
        "upmMode": "disabled" if args.no_upm else "enabled",
        # Linux IL2CPP imports its toolchain packages through UPM before the build, even with --no-upm.
        "packageImportUpmMode": "enabled" if linux_il2cpp else None,
        "scratchRoot": str(run_root),
        "topic": topic,
        "payload": payload,
        "rmwImplementation": args.rmw_implementation,
        "scriptingBackend": args.scripting_backend,
        "removedUnityEnv": removed_env,
        "unityPathEvidence": path_evidence(unity_env, args.ros_distro),
        "logs": {},
        "markers": {},
        "exitCodes": {},
    }
    if args.target == "linux":
        summary["wsl2Distro"] = args.wsl2_distro
        summary["rosDomainId"] = args.ros_domain_id

    unity_editor_log = logs_root / "unity-editor-load.log"
    unity_build_log = logs_root / "unity-player-build.log"
    unity_player_log = logs_root / "unity-player-run.log"
    ros_echo_log = logs_root / "ros2-topic-echo.log"
    zenoh_router_log = logs_root / "zenoh-router.log"
    done_file = run_root / "external_echo_done.txt"
    summary_path = logs_root / "validation-summary.json"

    summary["logs"] = {
        "unityEditorLoad": str(unity_editor_log),
        "unityPlayerBuild": str(unity_build_log),
        "unityPlayerRun": str(unity_player_log),
        "ros2TopicEcho": str(ros_echo_log),
        "zenohRouter": str(zenoh_router_log),
        "summary": str(summary_path),
    }

    player = None
    zenoh_router = None
    try:
        project_root = prepare_project(run_root, artifact_zip, args.target, topic, payload, args.scripting_backend)
        player_exe = (
            run_root / "Player" / "R2FUPlayerSmoke.exe"
            if args.target == "windows"
            else run_root / "Player" / "R2FUPlayerSmoke.x86_64"
        )
        summary["projectRoot"] = str(project_root)
        summary["playerPath"] = str(player_exe)

        if linux_il2cpp:
            # The Editor registers sysroot/toolchain packages at startup, for the active build target, and
            # only when their assemblies already exist. Switching the target inside the build session is
            # too late ("Unable to find an Linux Sysroot"), so import the packages in a first launch with
            # Linux as the active target, and start the build launch with Linux active as well.
            import_result = run_logged(
                "unity package import",
                [
                    str(unity_editor),
                    "-projectPath",
                    str(project_root),
                    "-batchmode",
                    "-nographics",
                    "-quit",
                    "-buildTarget",
                    "Linux64",
                    "-logFile",
                    str(logs_root / "unity-package-import-editor.log"),
                ],
                project_root,
                logs_root / "unity-package-import.log",
                max(args.timeout_seconds, 900),
                env=unity_env,
            )
            summary["exitCodes"]["packageImport"] = import_result.returncode
            require_success_exit_code(import_result.returncode, "unity package import")

        build_command = [
            str(unity_editor),
            "-projectPath",
            str(project_root),
            "-batchmode",
            "-nographics",
            "-quit",
            "-executeMethod",
            "R2FUPlayerSmokeBuilder.Build",
            "-r2fuSmokeBuildPath",
            str(player_exe),
            "-r2fuScriptingBackend",
            args.scripting_backend,
            "-r2fuTarget",
            args.target,
            "-logFile",
            str(unity_build_log),
        ]
        if linux_il2cpp:
            build_command.extend(["-buildTarget", "Linux64"])
        if args.no_upm:
            build_command.append("-noUpm")
        # IL2CPP transpiles to C++ and compiles natively, which is far slower than Mono.
        build_timeout = max(args.timeout_seconds, 1800 if args.scripting_backend == "il2cpp" else 300)
        build_result = run_logged(
            "unity player build",
            build_command,
            project_root,
            unity_editor_log,
            build_timeout,
            env=unity_env,
        )
        summary["exitCodes"]["playerBuild"] = build_result.returncode
        if not unity_build_log.exists():
            raise RuntimeError(f"Unity build log was not written: {unity_build_log}")
        if MARKER_EDITOR_LOAD not in unity_build_log.read_text(encoding="utf-8", errors="replace"):
            raise RuntimeError(f"Missing {MARKER_EDITOR_LOAD} in {unity_build_log}")
        if MARKER_PLAYER_BUILD not in unity_build_log.read_text(encoding="utf-8", errors="replace"):
            raise RuntimeError(f"Missing {MARKER_PLAYER_BUILD} in {unity_build_log}")

        if args.rmw_implementation == "rmw_zenoh_cpp" and args.zenoh_router:
            router_exe = require_file(args.zenoh_router, "rmw_zenohd.exe")
            enter_env = require_file(args.enter_env, "Enter-Ros2 env wrapper")
            zenoh_router = launch_zenoh_router(enter_env, router_exe, zenoh_router_log)
            # The router binds tcp/[::]:7447 (IPv6); gate on its own startup log line rather
            # than a TCP probe so we do not depend on the bind address or v4/v6 stack.
            if not wait_for_marker(zenoh_router_log, "Started Zenoh router", 120):
                raise RuntimeError("Zenoh router did not report startup within 120s")

        if args.target == "linux" and not wsl2_ros_available(args.wsl2_distro, args.ros_distro):
            summary["verdict"] = "R2FU_LINUX_PLAYER_UNVERIFIED_NO_ROS2"
            summary["unverifiedReason"] = f"WSL2 distro '{args.wsl2_distro}' has no discoverable ros2 executable."
            return_code = EXIT_UNVERIFIED
            return return_code
        if args.target == "linux":
            player = launch_linux_player(
                player_exe,
                unity_player_log,
                done_file,
                args.wsl2_distro,
                args.ros_distro,
                args.rmw_implementation,
                args.ros_domain_id,
            )
        else:
            player = launch_player(
                player_exe,
                unity_player_log,
                done_file,
                args.timeout_seconds,
                env_with_rmw(unity_env, args.rmw_implementation),
            )
        if not wait_for_marker(unity_player_log, MARKER_SAME_PROCESS_LIFECYCLE, args.timeout_seconds):
            raise RuntimeError(f"Missing {MARKER_SAME_PROCESS_LIFECYCLE} in {unity_player_log}")
        if not wait_for_marker(unity_player_log, MARKER_INTERNAL_PUBSUB, args.timeout_seconds):
            raise RuntimeError(f"Missing {MARKER_INTERNAL_PUBSUB} in {unity_player_log}")

        echo = run_external_echo(
            args,
            topic,
            ros_echo_log,
            args.timeout_seconds,
            env=sanitized_echo_env(os.environ, args.rmw_implementation),
        )
        summary["exitCodes"]["externalEcho"] = echo.returncode
        require_success_exit_code(echo.returncode, "External echo")
        echo_text = ros_echo_log.read_text(encoding="utf-8", errors="replace")
        if payload not in echo_text:
            raise RuntimeError(f"External echo did not contain expected payload '{payload}'. See {ros_echo_log}")
        with ros_echo_log.open("a", encoding="utf-8") as log:
            log.write(f"\n{MARKER_EXTERNAL_ECHO}\n")
        done_file.write_text("external echo pass\n", encoding="utf-8")
        try:
            player_exit = player.wait(timeout=20)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Player failed to exit gracefully within 20 seconds") from exc
        require_success_exit_code(player_exit, "Player")
        assert_no_native_load_errors(unity_player_log)

        summary["verdict"] = args.success_verdict
        return_code = EXIT_SUCCESS
    except Exception as exc:
        summary["verdict"] = "R2FU_PLAYER_SMOKE_EXTERNAL_ECHO_FAIL"
        summary["error"] = str(exc)
        return_code = EXIT_FAILURE
    finally:
        if player is not None:
            if player.poll() is None:
                # Kill the full Windows process tree so Player child processes do not linger.
                kill_process_tree(player.pid)
                if args.target == "linux":
                    stop_linux_process(args.wsl2_distro, re.escape(f"/{run_id}/Player/R2FUPlayerSmoke.x86_64"))
                try:
                    player.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    player.kill()
                    player.wait(timeout=10)
            summary["exitCodes"]["player"] = player.returncode
        if zenoh_router is not None:
            if zenoh_router.poll() is None:
                # The router runs as rmw_zenohd under the ROS env-wrapper python; terminate()
                # would only kill the wrapper and orphan rmw_zenohd (holding port 7447). Kill
                # the whole tree.
                kill_process_tree(zenoh_router.pid)
                try:
                    zenoh_router.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            summary["exitCodes"]["zenohRouter"] = zenoh_router.returncode
        summary["markers"] = collect_markers(
            [unity_editor_log, unity_build_log, unity_player_log, ros_echo_log]
        )
        summary["nativeLoadErrors"] = find_native_load_errors(unity_player_log)
        write_summary(summary_path, summary)
        print(f"Validation summary written to: {summary_path}")
        print(f"Verdict: {summary['verdict']}")
        if "error" in summary:
            print(f"Error: {summary['error']}", file=sys.stderr)
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
