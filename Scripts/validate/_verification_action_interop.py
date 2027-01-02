#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Zenoh router launcher and Unity Player <-> rclpy Action interop verification."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT / "validate") not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT / "validate"))
from _verification_env import (  # noqa: E402
    apply_env_overrides,
    finish_interop_server,
    popen_session_kwargs,
    rmw_env_override,
    terminate_process_tree,
    verify_reported_zip_sha256,
    verify_rmw_in_log_text,
)
from _verification_unity import (  # noqa: E402
    ENV_SCRIPT_NAMES,
    ensure_prepared_host,
    run_cmd,
)
from _verification_wsl_actions import (  # noqa: E402
    build_action_player,
    build_wsl_isolated_player_script,
    build_wsl_ros_python_script,
    cleanup_probe_sources,
    copy_probe_sources,
    validate_linux_log,
    wait_ready_file,
    win_to_wsl_path,
    write_lf_script,
)


def launch_zenoh_router_with_env(
    *, distro: str, ros2_windows_root: pathlib.Path, router_log: pathlib.Path,
    extra_env: dict[str, str], unset_env: tuple[str, ...],
) -> subprocess.Popen[str]:
    ros2_root = ros2_windows_root.resolve() / f"ros2_{distro}"
    router_exe = ros2_root / "Lib" / "rmw_zenoh_cpp" / "rmw_zenohd.exe"
    if not router_exe.is_file():
        raise FileNotFoundError(f"Zenoh router executable not found: {router_exe}")
    enter_env = SCRIPTS_ROOT / "env" / ENV_SCRIPT_NAMES[distro]
    router_log.parent.mkdir(parents=True, exist_ok=True)
    full_env = apply_env_overrides(os.environ, extra_env, unset_env)
    cmd = [sys.executable, "-B", str(enter_env), "--ros2-root", str(ros2_root), "--quiet", "--", str(router_exe)]
    with router_log.open("w", encoding="utf-8", errors="replace") as lf:
        return subprocess.Popen(
            cmd, cwd=str(SCRIPTS_ROOT.parent), env=full_env,
            stdout=lf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs(),
        )


def _run_player_interop_pair(
    *, target: str, backend: str, distro: str, expected_rmw: str, out_exe: pathlib.Path,
    py_script: pathlib.Path, attempt_dir: pathlib.Path, work: pathlib.Path,
    wsl2_distro: str, domain_id: int,
) -> tuple[bool, dict[str, object]]:
    rmw_env, unset_env = rmw_env_override(expected_rmw)
    stamp = int(time.time())
    act_a, ready_a = f"/rv_plc_{distro}_{backend}_{stamp}", work / f"ra_{backend}"
    act_b, ready_b = f"/rv_pls_{distro}_{backend}_{stamp}", work / f"rb_{backend}"
    py_log_a = attempt_dir / f"{backend}-player-client.py.log"
    pl_log_a = attempt_dir / f"{backend}-player-client.player.log"
    pl_log_b = attempt_dir / f"{backend}-player-server.player.log"
    py_log_b = attempt_dir / f"{backend}-player-server.py.log"

    if target == "windows":
        enter_env = SCRIPTS_ROOT / "env" / ENV_SCRIPT_NAMES[distro]
        py_cmd_a = [sys.executable, "-B", str(enter_env), "--temp-root", str(work / f"ta_{backend}"), "--quiet",
                    "--", "python", str(py_script), "server", act_a, str(ready_a)]
        py_cmd_b = [sys.executable, "-B", str(enter_env), "--temp-root", str(work / f"tb_{backend}"), "--quiet",
                    "--", "python", str(py_script), "client", act_b]
        pl_cmd_a = [str(out_exe), "-batchmode", "-nographics", "-logFile", str(pl_log_a),
                    "-rvActionMode", "client", "-rvActionName", act_a]
        pl_cmd_b = [str(out_exe), "-batchmode", "-nographics", "-logFile", str(pl_log_b),
                    "-rvActionMode", "server", "-rvActionName", act_b, "-rvReadyFile", str(ready_b)]
        pl_extra = {**rmw_env, "ROS_DOMAIN_ID": str(domain_id)}
        py_extra = {**rmw_env, "ROS_DOMAIN_ID": str(domain_id)}
        pl_env = apply_env_overrides(os.environ, pl_extra, unset_env)
        py_env = apply_env_overrides(os.environ, py_extra, unset_env)
    else:
        exe_wsl = win_to_wsl_path(wsl2_distro, out_exe)
        py_wsl = win_to_wsl_path(wsl2_distro, py_script)
        ra_wsl = win_to_wsl_path(wsl2_distro, ready_a)
        rb_wsl = win_to_wsl_path(wsl2_distro, ready_b)
        pla_wsl = win_to_wsl_path(wsl2_distro, pl_log_a)
        plb_wsl = win_to_wsl_path(wsl2_distro, pl_log_b)
        py_sh_a = write_lf_script(
            work / f"py_a_{backend}.sh",
            build_wsl_ros_python_script(distro=distro, rmw=expected_rmw, domain_id=domain_id, py_wsl=py_wsl, args=["server", act_a, ra_wsl]),
        )
        py_sh_b = write_lf_script(
            work / f"py_b_{backend}.sh",
            build_wsl_ros_python_script(distro=distro, rmw=expected_rmw, domain_id=domain_id, py_wsl=py_wsl, args=["client", act_b]),
        )
        pl_sh_a = write_lf_script(
            work / f"pl_a_{backend}.sh",
            build_wsl_isolated_player_script(
                exe_wsl=exe_wsl, log_wsl=pla_wsl, rmw=expected_rmw, domain_id=domain_id,
                extra_args=["-rvActionMode", "client", "-rvActionName", act_a],
            ),
        )
        pl_sh_b = write_lf_script(
            work / f"pl_b_{backend}.sh",
            build_wsl_isolated_player_script(
                exe_wsl=exe_wsl, log_wsl=plb_wsl, rmw=expected_rmw, domain_id=domain_id,
                extra_args=["-rvActionMode", "server", "-rvActionName", act_b, "-rvReadyFile", rb_wsl],
            ),
        )
        py_cmd_a = ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, py_sh_a)]
        py_cmd_b = ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, py_sh_b)]
        pl_cmd_a = ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, pl_sh_a)]
        pl_cmd_b = ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, pl_sh_b)]
        pl_env, py_env, pl_extra, py_extra = os.environ, os.environ, {}, {}

    # Direction A: Player client <-> rclpy server
    rc_pl_a: int | None = None
    rc_py_a: int | None = None
    err_a: str | None = None
    timed_out_a = False
    with py_log_a.open("w", encoding="utf-8") as plf:
        py_proc = subprocess.Popen(py_cmd_a, env=py_env, stdout=plf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs())
        try:
            err_a = wait_ready_file(ready_a, py_proc, f"{target} {backend} rclpy server")
            if err_a is None:
                rc_pl_a = run_cmd(pl_cmd_a, attempt_dir / f"{backend}-player-client-driver.log",
                                  cwd=out_exe.parent, env=pl_extra, unset_env=unset_env if target == "windows" else (), timeout_seconds=120)
                rc_py_a, timed_out_a = finish_interop_server(py_proc, client_rc=rc_pl_a, timeout_s=45.0)
            else:
                terminate_process_tree(py_proc)
                rc_py_a = py_proc.returncode
        finally:
            if py_proc.poll() is None:
                terminate_process_tree(py_proc)
    txt_pl_a = pl_log_a.read_text(encoding="utf-8", errors="ignore") if pl_log_a.is_file() else ""
    txt_py_a = py_log_a.read_text(encoding="utf-8", errors="ignore") if py_log_a.is_file() else ""
    rmw_ok_a, seen_a, _ = verify_rmw_in_log_text(txt_pl_a, expected_rmw, label=pl_log_a.name)
    ok_a = (
        err_a is None and not timed_out_a and rc_pl_a == 0 and rc_py_a == 0 and rmw_ok_a
        and (target != "linux" or validate_linux_log(txt_pl_a) is None)
        and "RV_PLAYER_RCLPY_CLIENT_ROUNDTRIP_PASS" in txt_pl_a
        and "RV_PLAYER_RCLPY_CLIENT_CANCEL_PASS" in txt_pl_a
        and "RV_PLAYER_PROBE_ALL_PASS" in txt_pl_a
        and "RCLPY_SERVER_DONE" in txt_py_a
    )
    dir_a: dict[str, object] = {
        "rcPlayer": rc_pl_a, "rcPy": rc_py_a,
        "playerLog": str(pl_log_a), "pyLog": str(py_log_a),
        "observedRmw": seen_a, "ok": ok_a,
    }
    if timed_out_a:
        dir_a["serverTimedOut"] = True
    if err_a is not None:
        dir_a["error"] = err_a

    # Direction B: Player server <-> rclpy client
    rc_pl_b: int | None = None
    rc_py_b: int | None = None
    err_b: str | None = None
    timed_out_b = False
    with pl_log_b.open("w", encoding="utf-8") as plf:
        pl_proc = subprocess.Popen(pl_cmd_b, cwd=str(out_exe.parent), env=pl_env, stdout=plf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs())
        try:
            err_b = wait_ready_file(ready_b, pl_proc, f"{target} {backend} Player server")
            if err_b is None:
                rc_py_b = run_cmd(py_cmd_b, py_log_b, cwd=work, env=py_extra, unset_env=unset_env if target == "windows" else (), timeout_seconds=120)
                rc_pl_b, timed_out_b = finish_interop_server(pl_proc, client_rc=rc_py_b, timeout_s=60.0)
            else:
                terminate_process_tree(pl_proc)
                rc_pl_b = pl_proc.returncode
        finally:
            if pl_proc.poll() is None:
                terminate_process_tree(pl_proc)
    txt_pl_b = pl_log_b.read_text(encoding="utf-8", errors="ignore") if pl_log_b.is_file() else ""
    txt_py_b = py_log_b.read_text(encoding="utf-8", errors="ignore") if py_log_b.is_file() else ""
    rmw_ok_b, seen_b, _ = verify_rmw_in_log_text(txt_pl_b, expected_rmw, label=pl_log_b.name)
    ok_b = (
        err_b is None and not timed_out_b and rc_pl_b == 0 and rc_py_b == 0 and rmw_ok_b
        and (target != "linux" or validate_linux_log(txt_pl_b) is None)
        and "RV_PLAYER_RCLPY_SERVER_PASS" in txt_pl_b
        and "RV_PLAYER_PROBE_ALL_PASS" in txt_pl_b
        and "RCLPY_CLIENT_CS_SERVER_ROUNDTRIP_PASS" in txt_py_b
        and "RCLPY_CLIENT_CS_SERVER_CANCEL_PASS" in txt_py_b
    )
    dir_b: dict[str, object] = {
        "rcPlayer": rc_pl_b, "rcPy": rc_py_b,
        "playerLog": str(pl_log_b), "pyLog": str(py_log_b),
        "observedRmw": seen_b, "ok": ok_b,
    }
    if timed_out_b:
        dir_b["serverTimedOut"] = True
    if err_b is not None:
        dir_b["error"] = err_b
    return (ok_a and ok_b), {"playerClientRclpyServer": dir_a, "rclpyClientPlayerServer": dir_b}


def run_player_rclpy_action_interop(
    item: dict[str, object], *, r2fu_root: pathlib.Path, zip_path: pathlib.Path,
    zip_sha256: str, test_source_commit: str, unity_editor: pathlib.Path,
    scratch_root: pathlib.Path, attempt_dir: pathlib.Path, attempt_num: int,
    attempt_log: pathlib.Path, wsl2_distro: str,
) -> tuple[int, list[str], dict[str, object]]:
    distro = str(item["distro"])
    target = "linux" if item["platform"] == "ubuntu_wsl2_x86_64" else "windows"
    expected_rmw = str(item.get("rmw") or "rmw_fastrtps_cpp")
    rmw_env, unset_env = rmw_env_override(expected_rmw)
    host_template = r2fu_root / "tests" / "UnityTestHost"
    probe_dir = host_template / "Probes" / "ReleaseFeatures"
    py_script = probe_dir / "Interop" / "rclpy_action.py"
    host_dir = scratch_root / "h" / f"{distro}-{target}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    ti = ensure_prepared_host(
        host_template=host_template, host_dir=host_dir, zip_path=zip_path,
        zip_sha256=zip_sha256, test_source_commit=test_source_commit, log_path=attempt_dir / "prepare.log",
    )
    sha_err = verify_reported_zip_sha256(ti.get("zipSha256"), zip_sha256, label="Player interop test-input.json")
    if sha_err:
        return 4, [], {"error": sha_err, "testInput": ti}
    copied = copy_probe_sources(probe_dir, host_dir)
    results: dict[str, object] = {}
    all_ok = True
    last_cmd: list[str] = []
    try:
        for backend in ("mono", "il2cpp"):
            work = scratch_root / "api" / distro / target / backend / f"a{attempt_num}"
            if work.exists():
                shutil.rmtree(work)
            work.mkdir(parents=True, exist_ok=True)
            exe_name = "Probe.x86_64" if target == "linux" else "Probe.exe"
            out_exe = work / exe_name
            brc, last_cmd = build_action_player(
                unity_editor=unity_editor, host_dir=host_dir, out_exe=out_exe,
                target=target, backend=backend, attempt_dir=attempt_dir, env=rmw_env, unset_env=unset_env,
            )
            if brc != 0 or not out_exe.is_file():
                results[backend] = {
                    "buildExitCode": brc,
                    "buildLog": str(attempt_dir / f"build-{target}-{backend}.log"),
                    "ok": False,
                }
                all_ok = False
                continue
            ok, detail = _run_player_interop_pair(
                target=target, backend=backend, distro=distro, expected_rmw=expected_rmw,
                out_exe=out_exe, py_script=py_script, attempt_dir=attempt_dir,
                work=work, wsl2_distro=wsl2_distro, domain_id=47 if target == "windows" else 48,
            )
            results[backend] = detail
            if not ok:
                all_ok = False
        attempt_log.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        return (0 if all_ok else 1), last_cmd, results
    finally:
        cleanup_probe_sources(copied)
