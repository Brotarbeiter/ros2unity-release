#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Unity Action/WakeSpin/Array/WStrings and bidirectional rclpy interop verification handlers."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import zipfile

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT / "validate") not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT / "validate"))
from _verification_action_interop import launch_zenoh_router_with_env  # noqa: E402
from _verification_wsl_actions import (  # noqa: E402
    EXPECTED_SELF_MARKERS,
    cleanup_probe_sources,
    copy_probe_sources,
    run_rclpy_action_interop_linux,
    run_unity_actions_linux,
    wait_ready_file,
)
from _verification_env import (  # noqa: E402
    apply_env_overrides,
    finish_interop_server,
    popen_session_kwargs,
    rmw_env_override,
    terminate_process_tree,
    verify_reported_zip_sha256,
    verify_rmw_in_log_text,
)
from _verification_ledger import parse_nunit_passed_test_names, parse_nunit_xml_counts  # noqa: E402

EXPECTED_ACTIONS_EDITMODE_TESTS = (
    "Ros2NodeActionSyncAsyncAndCancel",
    "FixedArraysValidationAndRoundtrip",
    "WStringsReuseAndEmojiRoundtrip",
    "WakeSpinInterruptsWaitPromptly",
)
from _verification_unity import (  # noqa: E402
    ENV_SCRIPT_NAMES,
    ensure_prepared_host,
    prepare_zenoh_port_override,
    run_cmd,
    wait_for_idle_toolchain,
)


def run_unity_actions_item(
    item: dict[str, object],
    *,
    r2fu_root: pathlib.Path,
    zip_path: pathlib.Path,
    zip_sha256: str,
    test_source_commit: str,
    unity_editor: pathlib.Path,
    scratch_root: pathlib.Path,
    attempt_dir: pathlib.Path,
    attempt_num: int,
    attempt_log: pathlib.Path,
    ros2_windows_root: pathlib.Path | None = None,
    wsl2_distro: str = "Ubuntu",
    zenoh_port: int | None = None,
) -> tuple[int, list[str], dict[str, object]]:
    r2fu_root, zip_path, unity_editor = r2fu_root.resolve(), zip_path.resolve(), unity_editor.resolve()
    scratch_root, attempt_dir, attempt_log = scratch_root.resolve(), attempt_dir.resolve(), attempt_log.resolve()
    if str(item.get("platform")) == "ubuntu_wsl2_x86_64":
        return run_unity_actions_linux(
            item, r2fu_root=r2fu_root, zip_path=zip_path, zip_sha256=zip_sha256,
            test_source_commit=test_source_commit, unity_editor=unity_editor,
            scratch_root=scratch_root, attempt_dir=attempt_dir, attempt_num=attempt_num,
            wsl2_distro=wsl2_distro,
        )
    distro = str(item["distro"])
    expected_rmw = str(item.get("rmw") or "rmw_fastrtps_cpp")
    rmw_env, unset_env = rmw_env_override(expected_rmw)
    host_template = r2fu_root / "tests" / "UnityTestHost"
    probe_dir = host_template / "Probes" / "ReleaseFeatures"
    host_dir = scratch_root / "h" / distro
    attempt_dir.mkdir(parents=True, exist_ok=True)
    ti = ensure_prepared_host(
        host_template=host_template, host_dir=host_dir, zip_path=zip_path,
        zip_sha256=zip_sha256, test_source_commit=test_source_commit, log_path=attempt_dir / "prepare.log",
    )
    sha_err = verify_reported_zip_sha256(ti.get("zipSha256"), zip_sha256, label="Unity Actions test-input.json")
    if sha_err:
        return 4, [], {"error": sha_err, "testInput": ti}
    copied: list[pathlib.Path] = []
    temp_test_dir = host_dir / "Assets" / "Tests" / "ReleaseFeatures"
    temp_test_dir.mkdir(parents=True, exist_ok=True)
    router_proc: subprocess.Popen[str] | None = None
    extra_meta: dict[str, object] = {}
    try:
        for name in ("R2FU.ReleaseFeatures.EditMode.asmdef", "ReleaseActionWakeEditModeTests.cs"):
            dst = temp_test_dir / name
            shutil.copy2(probe_dir / name, dst)
            copied.append(dst)
        copied.extend(copy_probe_sources(probe_dir, host_dir))
        if expected_rmw == "rmw_zenoh_cpp":
            if ros2_windows_root is None:
                return 2, [], {"error": "ros2_windows_root is required for rmw_zenoh_cpp"}
            # Ensure no external router/toolchain process is running before launching our own router.
            wait_for_idle_toolchain()
            z_env, port_mode = prepare_zenoh_port_override(zip_path, scratch_root / "zcfg", zenoh_port)
            rmw_env.update(z_env)
            extra_meta["zenohPort"] = port_mode
            router_proc = launch_zenoh_router_with_env(
                distro=distro, ros2_windows_root=ros2_windows_root,
                router_log=attempt_dir / "zenoh-router.log", extra_env=rmw_env, unset_env=unset_env,
            )
            time.sleep(1.0)
            if router_proc.poll() is not None:
                return 1, [], {**extra_meta, "error": f"Zenoh router exited early ({router_proc.returncode})"}
        ignored_pids = (router_proc.pid,) if router_proc is not None and router_proc.poll() is None else ()
        wait_for_idle_toolchain(ignored_tree_root_pids=ignored_pids)
        xml_path = attempt_dir / "EditMode-Actions.xml"
        em_log = attempt_dir / "EditMode-Actions.log"
        em_cmd = [
            str(unity_editor), "-batchmode", "-nographics", "-projectPath", str(host_dir),
            "-runTests", "-testPlatform", "EditMode", "-testFilter", "ReleaseActionWakeEditModeTests",
            "-testResults", str(xml_path), "-logFile", str(em_log),
        ]
        rc = run_cmd(em_cmd, attempt_log, cwd=host_dir, env=rmw_env, unset_env=unset_env, timeout_seconds=900)
        counts = parse_nunit_xml_counts(xml_path) if xml_path.is_file() else {}
        passed_names = parse_nunit_passed_test_names(xml_path) if xml_path.is_file() else []
        missing_tests = [name for name in EXPECTED_ACTIONS_EDITMODE_TESTS if name not in passed_names]
        if em_log.is_file():
            rmw_ok, seen, rmw_err = verify_rmw_in_log_text(em_log.read_text(encoding="utf-8", errors="ignore"), expected_rmw, label=em_log.name)
            if not rmw_ok:
                return (rc if rc != 0 else 2), em_cmd, {**extra_meta, "counts": counts, "observedRmw": seen, "error": rmw_err}
        if (
            rc != 0
            or counts.get("failed") != 0
            or counts.get("skipped") != 0
            or counts.get("inconclusive") != 0
            or counts.get("passed") != len(EXPECTED_ACTIONS_EDITMODE_TESTS)
            or missing_tests
        ):
            return (rc if rc != 0 else 1), em_cmd, {**extra_meta, "counts": counts, "passedTests": passed_names, "missingTests": missing_tests}
        player_meta: dict[str, object] = {}
        for backend in ("mono", "il2cpp"):
            ignored_pids = (router_proc.pid,) if router_proc is not None and router_proc.poll() is None else ()
            wait_for_idle_toolchain(ignored_tree_root_pids=ignored_pids)
            out_exe = scratch_root / "ap" / distro / expected_rmw / backend / f"a{attempt_num}" / "Probe.exe"
            b_cmd = [
                str(unity_editor), "-batchmode", "-nographics", "-projectPath", str(host_dir),
                "-executeMethod", "ReleaseActionPlayerBuilder.Build",
                "-rvBuildPath", str(out_exe), "-rvTarget", "windows", "-rvBackend", backend,
                "-logFile", str(attempt_dir / f"build-{backend}.log"),
            ]
            brc = run_cmd(b_cmd, attempt_dir / f"build-{backend}-driver.log", cwd=host_dir, env=rmw_env, unset_env=unset_env, timeout_seconds=1800)
            if brc != 0 or not out_exe.is_file():
                return (brc if brc != 0 else 1), b_cmd, {**extra_meta, "counts": counts, "failedBackend": backend}
            r_log = attempt_dir / f"run-{backend}.log"
            rrc = run_cmd(
                [str(out_exe), "-batchmode", "-nographics", "-logFile", str(r_log)],
                attempt_dir / f"run-{backend}-driver.log", cwd=out_exe.parent,
                env=rmw_env, unset_env=unset_env, timeout_seconds=180,
            )
            txt = r_log.read_text(encoding="utf-8", errors="ignore") if r_log.is_file() else ""
            rmw_ok, seen, rmw_err = verify_rmw_in_log_text(txt, expected_rmw, label=r_log.name)
            found = {m: (m in txt) for m in EXPECTED_SELF_MARKERS}
            player_meta[backend] = {"exitCode": rrc, "markers": found, "observedRmw": seen}
            if not rmw_ok:
                player_meta[backend]["error"] = rmw_err
                return (rrc if rrc != 0 else 2), b_cmd, {**extra_meta, "counts": counts, "players": player_meta}
            if rrc != 0 or not all(found.values()):
                return (rrc if rrc != 0 else 1), b_cmd, {**extra_meta, "counts": counts, "players": player_meta}
        return 0, em_cmd, {**extra_meta, "counts": counts, "players": player_meta}
    finally:
        if router_proc is not None and router_proc.poll() is None:
            terminate_process_tree(router_proc)
        if temp_test_dir.exists():
            shutil.rmtree(temp_test_dir, ignore_errors=True)
        meta_dir = temp_test_dir.with_suffix(".meta")
        if meta_dir.exists():
            meta_dir.unlink()
        cleanup_probe_sources(copied)


def run_rclpy_action_interop(
    item: dict[str, object],
    *,
    r2fu_root: pathlib.Path,
    zip_path: pathlib.Path,
    scratch_root: pathlib.Path,
    attempt_dir: pathlib.Path,
    attempt_num: int,
    attempt_log: pathlib.Path,
    wsl2_distro: str = "Ubuntu",
) -> tuple[int, list[str], dict[str, object]]:
    r2fu_root, zip_path = r2fu_root.resolve(), zip_path.resolve()
    scratch_root, attempt_dir, attempt_log = scratch_root.resolve(), attempt_dir.resolve(), attempt_log.resolve()
    if str(item.get("platform")) == "ubuntu_wsl2_x86_64":
        return run_rclpy_action_interop_linux(
            item, r2fu_root=r2fu_root, zip_path=zip_path, scratch_root=scratch_root,
            attempt_dir=attempt_dir, attempt_num=attempt_num, attempt_log=attempt_log,
            wsl2_distro=wsl2_distro,
        )
    distro = str(item["distro"])
    expected_rmw = str(item.get("rmw") or "rmw_fastrtps_cpp")
    rmw_env, unset_env = rmw_env_override(expected_rmw)
    interop_src = r2fu_root / "tests" / "UnityTestHost" / "Probes" / "ReleaseFeatures" / "Interop"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    work = scratch_root / "ip" / distro / f"a{attempt_num}"
    if work.exists():
        shutil.rmtree(work)
    ext = work / "z"
    proj = work / "cs"
    proj.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(ext)
    plugins = ext / "Ros2ForUnity" / "Plugins"
    native_dir = plugins / "Windows" / "x86_64"
    refs = "\n".join(
        f'    <Reference Include="{p.stem}"><HintPath>{p}</HintPath><Private>true</Private></Reference>'
        for p in sorted(plugins.glob("*.dll"))
    )
    csproj = (
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
        '<TargetFramework>net10.0</TargetFramework><Nullable>disable</Nullable></PropertyGroup>'
        f'<ItemGroup>\n{refs}\n</ItemGroup></Project>\n'
    )
    (proj / "RVInterop.csproj").write_text(csproj, encoding="utf-8")
    shutil.copy2(interop_src / "Program.cs", proj / "Program.cs")
    build_cmd = ["dotnet", "build", str(proj / "RVInterop.csproj"), "-c", "Release"]
    brc = run_cmd(build_cmd, attempt_dir / "dotnet-build.log", cwd=proj, timeout_seconds=300)
    if brc != 0:
        return brc, build_cmd, {"error": "Interop dotnet build failed"}
    out_dir = proj / "bin" / "Release" / "net10.0"
    for entry in native_dir.iterdir():
        dst = out_dir / entry.name
        if entry.is_file():
            shutil.copy2(entry, dst)
        elif entry.is_dir():
            shutil.copytree(entry, dst, dirs_exist_ok=True)
    sys32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    cs_env = {
        "PATH": f"{out_dir};{sys32}",
        "AMENT_PREFIX_PATH": str(ext / "StreamingAssets" / "Ros2ForUnity"),
        "ROS2CS_SKIP_ENV_CHECK": "1",
        **rmw_env,
    }
    py_env = apply_env_overrides(os.environ, rmw_env, unset_env)
    py_script = interop_src / "rclpy_action.py"
    enter_env = SCRIPTS_ROOT / "env" / ENV_SCRIPT_NAMES[distro]
    exe = str(out_dir / "RVInterop.exe")
    wait_for_idle_toolchain()
    stamp = int(time.time())
    # Direction A: C# ActionClient <-> rclpy ActionServer
    act_a, ready_a = f"/rv_c2p_{distro}_{stamp}", work / "ready_a"
    py_log_a, cs_log_a = attempt_dir / "cs-client-py-server.py.log", attempt_dir / "cs-client-py-server.cs.log"
    rc_cs_a: int | None = None
    rc_py_a: int | None = None
    err_a: str | None = None
    timed_out_a = False
    with py_log_a.open("w", encoding="utf-8") as plf:
        py_proc = subprocess.Popen(
            [sys.executable, "-B", str(enter_env), "--temp-root", str(work / "ta"), "--quiet", "--", "python", str(py_script), "server", act_a, str(ready_a)],
            env=py_env, stdout=plf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs(),
        )
        try:
            err_a = wait_ready_file(ready_a, py_proc, "rclpy server", timeout_s=60.0)
            if err_a is None:
                rc_cs_a = run_cmd([exe, "client", act_a], cs_log_a, cwd=out_dir, env=cs_env, unset_env=unset_env, timeout_seconds=90)
                rc_py_a, timed_out_a = finish_interop_server(py_proc, client_rc=rc_cs_a, timeout_s=45.0)
            else:
                terminate_process_tree(py_proc)
                rc_py_a = py_proc.returncode
        finally:
            if py_proc.poll() is None:
                terminate_process_tree(py_proc)
    txt_cs_a = cs_log_a.read_text(encoding="utf-8", errors="ignore") if cs_log_a.is_file() else ""
    txt_py_a = py_log_a.read_text(encoding="utf-8", errors="ignore") if py_log_a.is_file() else ""
    ok_a = (
        err_a is None and not timed_out_a and rc_cs_a == 0 and rc_py_a == 0
        and "CS_CLIENT_RCLPY_SERVER_ROUNDTRIP_PASS" in txt_cs_a
        and "CS_CLIENT_RCLPY_SERVER_CANCEL_PASS" in txt_cs_a
        and "RCLPY_SERVER_DONE" in txt_py_a
    )
    dir_a: dict[str, object] = {
        "rcCs": rc_cs_a, "rcPy": rc_py_a, "csLog": str(cs_log_a), "pyLog": str(py_log_a), "ok": ok_a,
    }
    if timed_out_a:
        dir_a["serverTimedOut"] = True
    if err_a is not None:
        dir_a["error"] = err_a

    # Direction B: rclpy ActionClient <-> C# ActionServer
    act_b, ready_b = f"/rv_p2c_{distro}_{stamp}", work / "ready_b"
    cs_log_b, py_log_b = attempt_dir / "py-client-cs-server.cs.log", attempt_dir / "py-client-cs-server.py.log"
    full_cs_env = apply_env_overrides(os.environ, cs_env, unset_env)
    rc_cs_b: int | None = None
    rc_py_b: int | None = None
    err_b: str | None = None
    timed_out_b = False
    with cs_log_b.open("w", encoding="utf-8") as clf:
        cs_proc = subprocess.Popen(
            [exe, "server", act_b, str(ready_b)], cwd=str(out_dir), env=full_cs_env,
            stdout=clf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs(),
        )
        try:
            err_b = wait_ready_file(ready_b, cs_proc, "C# server", timeout_s=30.0)
            if err_b is None:
                rc_py_b = run_cmd(
                    [sys.executable, "-B", str(enter_env), "--temp-root", str(work / "tb"), "--quiet", "--", "python", str(py_script), "client", act_b],
                    py_log_b, cwd=SCRIPTS_ROOT.parent, env=rmw_env, unset_env=unset_env, timeout_seconds=90,
                )
                rc_cs_b, timed_out_b = finish_interop_server(cs_proc, client_rc=rc_py_b, timeout_s=45.0)
            else:
                terminate_process_tree(cs_proc)
                rc_cs_b = cs_proc.returncode
        finally:
            if cs_proc.poll() is None:
                terminate_process_tree(cs_proc)
    txt_py_b = py_log_b.read_text(encoding="utf-8", errors="ignore") if py_log_b.is_file() else ""
    txt_cs_b = cs_log_b.read_text(encoding="utf-8", errors="ignore") if cs_log_b.is_file() else ""
    ok_b = (
        err_b is None and not timed_out_b and rc_cs_b == 0 and rc_py_b == 0
        and "RCLPY_CLIENT_CS_SERVER_ROUNDTRIP_PASS" in txt_py_b
        and "RCLPY_CLIENT_CS_SERVER_CANCEL_PASS" in txt_py_b
        and "CS_SERVER_RCLPY_CLIENT_PASS" in txt_cs_b
    )
    dir_b: dict[str, object] = {
        "rcCs": rc_cs_b, "rcPy": rc_py_b, "csLog": str(cs_log_b), "pyLog": str(py_log_b), "ok": ok_b,
    }
    if timed_out_b:
        dir_b["serverTimedOut"] = True
    if err_b is not None:
        dir_b["error"] = err_b
    summary = {"csClientRclpyServer": dir_a, "rclpyClientCsServer": dir_b}
    attempt_log.parent.mkdir(parents=True, exist_ok=True)
    attempt_log.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return (0 if ok_a and ok_b else 1), [exe, str(py_script)], summary
