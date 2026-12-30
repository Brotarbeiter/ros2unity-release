#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Process runners and WSL2/Zenoh cleanup helpers for Player smoke."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from _smoke_editor_helpers import WORKSPACE_ROOT, require_file  # noqa: E402

def run_logged(
    name: str,
    command: list[str],
    cwd: Path,
    log_path: Path,
    timeout_seconds: int,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    # Stream directly to a log file and kill the full process tree on timeout so lingering
    # grandchildren (for example Unity crash reporters) cannot block communicate() or leak.
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    timed_out = False
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        log.write(f"==> {name}\n")
        log.write(f"cwd: {cwd}\n")
        log.write("cmd: " + " ".join(command) + "\n\n")
        log.flush()
        process = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            text=True,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_process_tree(process.pid)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            log.write(f"\ntimedOutAfterSeconds: {timeout_seconds}\n")
        log.write(f"\nexitCode: {process.returncode}\n")
        log.write(f"elapsedSeconds: {time.monotonic() - started:.3f}\n")
    if timed_out:
        raise RuntimeError(f"{name} timed out after {timeout_seconds} seconds. See {log_path}")
    if process.returncode != 0:
        raise RuntimeError(f"{name} failed with exit code {process.returncode}. See {log_path}")
    return subprocess.CompletedProcess(command, process.returncode, stdout="")



def launch_player(
    player_exe: Path,
    player_log: Path,
    done_file: Path,
    timeout_seconds: int,
    env: dict[str, str],
) -> subprocess.Popen[str]:
    command = [
        str(player_exe),
        "-batchmode",
        "-nographics",
        "-logFile",
        str(player_log),
        "-r2fuSmokeDoneFile",
        str(done_file),
    ]
    return subprocess.Popen(
        command,
        cwd=str(player_exe.parent),
        env=env,
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def launch_linux_player(
    player_path: Path,
    player_log: Path,
    done_file: Path,
    wsl_distro: str,
    ros_distro: str,
    rmw_implementation: str | None,
    ros_domain_id: int,
) -> subprocess.Popen[str]:
    player_linux_path = subprocess.check_output(
        ["wsl.exe", "-d", wsl_distro, "-e", "wslpath", "-a", "-u", str(player_path)],
        text=True,
        timeout=30,
    ).strip()
    log_linux_path = subprocess.check_output(
        ["wsl.exe", "-d", wsl_distro, "-e", "wslpath", "-a", "-u", str(player_log)],
        text=True,
        timeout=30,
    ).strip()
    done_linux_path = subprocess.check_output(
        ["wsl.exe", "-d", wsl_distro, "-e", "wslpath", "-a", "-u", str(done_file)],
        text=True,
        timeout=30,
    ).strip()
    command = build_linux_player_command(
        player_linux_path=player_linux_path,
        log_linux_path=log_linux_path,
        done_linux_path=done_linux_path,
        rmw_implementation=rmw_implementation,
        ros_domain_id=ros_domain_id,
    )
    return subprocess.Popen(
        ["wsl.exe", "-d", wsl_distro, "-e", "bash", "--noprofile", "--norc", "-c", command],
        cwd=str(WORKSPACE_ROOT),
        text=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def build_linux_player_command(
    *,
    player_linux_path: str,
    log_linux_path: str,
    done_linux_path: str,
    rmw_implementation: str | None,
    ros_domain_id: int,
) -> str:
    clean_environment = [
        "HOME=/tmp",
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        # Unity 6 Linux Players crash at startup (SIGSEGV, "window backend: (null)") without a display
        # or an SDL video driver, even with -batchmode -nographics.
        "SDL_VIDEODRIVER=dummy",
        f"ROS_DOMAIN_ID={ros_domain_id}",
    ]
    if rmw_implementation:
        clean_environment.append(f"RMW_IMPLEMENTATION={rmw_implementation}")
    return (
        "exec env -i "
        + " ".join(shlex.quote(value) for value in clean_environment)
        + " "
        + f"{shlex.quote(player_linux_path)} -batchmode -nographics -logFile {shlex.quote(log_linux_path)} "
        + f"-r2fuSmokeDoneFile {shlex.quote(done_linux_path)}"
    )


def launch_zenoh_router(
    enter_env: Path,
    router_exe: Path,
    router_log: Path,
) -> subprocess.Popen[str]:
    router_log.parent.mkdir(parents=True, exist_ok=True)
    # Launch via the ROS env wrapper so zenohc.dll and friends are on PATH. The router
    # listens on localhost:7447 by default, which the default rmw_zenoh session config
    # connects to, so co-located peers discover each other without further config.
    command = [sys.executable, str(enter_env), "--quiet", "--", str(router_exe)]
    with router_log.open("w", encoding="utf-8", errors="replace") as log:
        return subprocess.Popen(
            command,
            cwd=str(WORKSPACE_ROOT),
            text=True,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def kill_process_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def stop_linux_process(wsl_distro: str, pattern: str) -> None:
    """Terminate lingering Linux processes inside WSL2 matching one run-scoped regex."""
    try:
        subprocess.run(
            ["wsl.exe", "-d", wsl_distro, "-e", "pkill", "-KILL", "-f", "--", pattern],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_bounded_to_file(
    name: str,
    command: list[str],
    cwd: Path,
    log_path: Path,
    timeout_seconds: int,
    env: dict[str, str] | None,
    wsl_cleanup: tuple[str, str] | None = None,
) -> subprocess.Popen[str]:
    # Write child output to a file (not a PIPE) and bound the run by killing the whole
    # process tree on timeout. This avoids subprocess.run() blocking forever in communicate()
    # when a lingering grandchild (e.g. a zenoh session) keeps the inherited stdout pipe open.
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8", errors="replace") as log:
        log.write(f"==> {name}\n")
        log.write(f"cwd: {cwd}\n")
        log.write("cmd: " + " ".join(command) + "\n\n")
        log.flush()
        proc = subprocess.Popen(
            command, cwd=str(cwd), env=env, text=True, stdout=log, stderr=subprocess.STDOUT
        )
        try:
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc.pid)
            if wsl_cleanup is not None:
                stop_linux_process(wsl_cleanup[0], wsl_cleanup[1])
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        log.write(f"\nexitCode: {proc.returncode}\n")
    return proc


def build_linux_echo_command(
    *, ros_distro: str, topic: str, rmw_implementation: str | None, ros_domain_id: int
) -> str:
    ros_setup = shlex.quote(f"/opt/ros/{ros_distro}/setup.bash")
    unset_communication = " ".join(
        f"unset {name};"
        for name in (
            "ROS_DISCOVERY_SERVER",
            "ROS_AUTOMATIC_DISCOVERY_RANGE",
            "ROS_STATIC_PEERS",
            "ROS_LOCALHOST_ONLY",
            "FASTRTPS_DEFAULT_PROFILES_FILE",
            "FASTDDS_DEFAULT_PROFILES_FILE",
            "CYCLONEDDS_URI",
            "RMW_IMPLEMENTATION",
        )
    )
    exports = [f"export ROS_DOMAIN_ID={shlex.quote(str(ros_domain_id))};"]
    if rmw_implementation:
        exports.append(f"export RMW_IMPLEMENTATION={shlex.quote(rmw_implementation)};")
    return (
        f"if [ -f {ros_setup} ]; then source {ros_setup}; fi; "
        + unset_communication
        + " "
        + " ".join(exports)
        + " ros2 topic echo --once "
        + shlex.quote(topic)
        + " std_msgs/msg/String --no-daemon --spin-time 15"
    )


def run_external_echo(
    args: argparse.Namespace,
    topic: str,
    log_path: Path,
    timeout_seconds: int,
    env: dict[str, str] | None = None,
) -> subprocess.Popen[str]:
    if args.target == "linux":
        command_text = build_linux_echo_command(
            ros_distro=args.ros_distro,
            topic=topic,
            rmw_implementation=args.rmw_implementation,
            ros_domain_id=args.ros_domain_id,
        )
        return run_bounded_to_file(
            "external ros2 topic echo",
            ["wsl.exe", "-d", args.wsl2_distro, "-e", "bash", "-lc", command_text],
            WORKSPACE_ROOT,
            log_path,
            timeout_seconds,
            env,
            wsl_cleanup=(args.wsl2_distro, re.escape(topic)),
        )
    enter_env = require_file(args.enter_env, f"Enter-Ros2{args.ros_distro.capitalize()}Env.py")
    if args.ros2_python.is_file() and args.ros2_script.is_file():
        ros_command = [
            str(args.ros2_python.resolve()),
            str(args.ros2_script.resolve()),
            "topic",
            "echo",
            "--once",
            topic,
            "std_msgs/msg/String",
            "--no-daemon",
            "--spin-time",
            "15",
        ]
    else:
        ros_command = [
            "ros2",
            "topic",
            "echo",
            "--once",
            topic,
            "std_msgs/msg/String",
            "--no-daemon",
            "--spin-time",
            "15",
        ]

    # The env carries RMW_IMPLEMENTATION (via env_with_rmw); the ROS env wrapper now preserves
    # an explicit caller RMW choice, so the external echo runs on the same transport as the player.
    command = [sys.executable, str(enter_env), "--quiet", "--"] + ros_command
    return run_bounded_to_file(
        "external ros2 topic echo", command, WORKSPACE_ROOT, log_path, timeout_seconds, env
    )


