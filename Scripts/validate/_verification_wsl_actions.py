#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""WSL2 Linux action verification and shared probe build utilities."""

from __future__ import annotations

import json
import pathlib
import shlex
import shutil
import subprocess
import sys
import time
import zipfile

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT / "validate") not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT / "validate"))
from _verification_env import (  # noqa: E402
    STALE_RMW_ENV_VARS,
    finish_interop_server,
    popen_session_kwargs,
    rmw_env_override,
    terminate_process_tree,
    verify_reported_zip_sha256,
    verify_rmw_in_log_text,
)
from _verification_unity import (  # noqa: E402
    ensure_prepared_host,
    run_cmd,
    wait_for_idle_toolchain,
)

EXPECTED_SELF_MARKERS = (
    "RV_ACTION_SYNC_PASS",
    "RV_ACTION_ASYNC_PASS",
    "RV_ACTION_CANCEL_PASS",
    "RV_ACTION_REJECT_PASS",
    "RV_ACTION_REMOVE_ACTIVE_PASS",
    "RV_ACTION_TIMEOUT_PASS",
    "RV_ARRAY_WSTRING_PASS",
    "RV_PLAYER_PROBE_ALL_PASS",
)
FORBIDDEN_LINUX_ERRORS = ("UnsatisfiedLinkError", "DllNotFoundException")
PROBE_FILES = (
    ("ReleaseActionPlayerProbe.cs", "Probe"),
    ("ReleaseActionPlayerProbe.Interop.cs", "Probe"),
    ("ReleaseActionPlayerBuilder.cs", "Editor"),
)
WSL_CLEAN_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def win_to_wsl_path(wsl2_distro: str, path: pathlib.Path) -> str:
    proc = subprocess.run(
        ["wsl.exe", "-d", wsl2_distro, "-e", "wslpath", "-u", str(path.resolve())],
        capture_output=True, text=True, check=True, timeout=30,
    )
    return proc.stdout.strip()


def write_lf_script(path: pathlib.Path, content: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return path


def build_wsl_isolated_player_script(
    *, exe_wsl: str, log_wsl: str, rmw: str, domain_id: int, extra_args: list[str],
) -> str:
    env_parts = [
        "HOME=/tmp",
        f"PATH={WSL_CLEAN_PATH}",
        "SDL_VIDEODRIVER=dummy",
        f"RMW_IMPLEMENTATION={rmw}",
        f"ROS_DOMAIN_ID={domain_id}",
    ]
    quoted_env = " ".join(shlex.quote(x) for x in env_parts)
    quoted_args = " ".join(shlex.quote(x) for x in extra_args)
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"chmod +x {shlex.quote(exe_wsl)}\n"
        f"exec env -i {quoted_env} {shlex.quote(exe_wsl)} -batchmode -nographics "
        f"-logFile {shlex.quote(log_wsl)} {quoted_args}\n"
    )


def build_wsl_ros_python_script(*, distro: str, rmw: str, domain_id: int, py_wsl: str, args: list[str]) -> str:
    # ROS setup.bash reads optional trace vars (e.g. AMENT_TRACE_SETUP_FILES) unset under set -u.
    unsets = " ".join(shlex.quote(name) for name in (*STALE_RMW_ENV_VARS, "RMW_IMPLEMENTATION"))
    quoted_args = " ".join(shlex.quote(a) for a in args)
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"unset {unsets}\n"
        f"set +u\n"
        f"source {shlex.quote(f'/opt/ros/{distro}/setup.bash')}\n"
        f"set -u\n"
        f"export RMW_IMPLEMENTATION={shlex.quote(rmw)} ROS_DOMAIN_ID={domain_id}\n"
        f"exec python3 {shlex.quote(py_wsl)} {quoted_args}\n"
    )


def validate_linux_log(txt: str) -> str | None:
    for needle in FORBIDDEN_LINUX_ERRORS:
        if needle in txt:
            return f"Forbidden Linux error found in player log: {needle}"
    return None


def wait_ready_file(
    ready_file: pathlib.Path, proc: subprocess.Popen[object], label: str, timeout_s: float = 120.0,
) -> str | None:
    deadline = time.monotonic() + timeout_s
    while not ready_file.exists():
        if proc.poll() is not None:
            return f"{label} exited early ({proc.returncode})"
        if time.monotonic() > deadline:
            return f"{label} ready timeout"
        time.sleep(0.1)
    return None


def copy_probe_sources(probe_dir: pathlib.Path, host_dir: pathlib.Path) -> list[pathlib.Path]:
    copied: list[pathlib.Path] = []
    for name, sub in PROBE_FILES:
        dst_dir = host_dir / "Assets" / sub
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / name
        shutil.copy2(probe_dir / name, dst)
        copied.append(dst)
    return copied


def cleanup_probe_sources(copied: list[pathlib.Path]) -> None:
    for path in copied:
        for target in (path, path.with_name(path.name + ".meta")):
            if target.exists():
                target.unlink()


def build_action_player(
    *, unity_editor: pathlib.Path, host_dir: pathlib.Path, out_exe: pathlib.Path,
    target: str, backend: str, attempt_dir: pathlib.Path,
    env: dict[str, str], unset_env: tuple[str, ...],
) -> tuple[int, list[str]]:
    wait_for_idle_toolchain()
    cmd = [
        str(unity_editor), "-batchmode", "-nographics", "-projectPath", str(host_dir),
        "-executeMethod", "ReleaseActionPlayerBuilder.Build",
        "-rvBuildPath", str(out_exe), "-rvTarget", target, "-rvBackend", backend,
        "-logFile", str(attempt_dir / f"build-{target}-{backend}.log"),
    ]
    rc = run_cmd(cmd, attempt_dir / f"build-{target}-{backend}-driver.log",
                 cwd=host_dir, env=env, unset_env=unset_env, timeout_seconds=1800)
    return rc, cmd


def build_linux_interop_csproj(plugins_dir: pathlib.Path) -> str:
    # Use POSIX paths relative to work/cs so WSL2 dotnet build resolves them without Windows drive letters.
    refs = "\n".join(
        f'    <Reference Include="{p.stem}"><HintPath>../z/Ros2ForUnity/Plugins/{p.name}</HintPath><Private>true</Private></Reference>'
        for p in sorted(plugins_dir.glob("*.dll"))
    )
    return (
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType>'
        '<TargetFramework>net8.0</TargetFramework><Nullable>disable</Nullable></PropertyGroup>'
        f'<ItemGroup>\n{refs}\n</ItemGroup></Project>\n'
    )


def run_unity_actions_linux(
    item: dict[str, object], *, r2fu_root: pathlib.Path, zip_path: pathlib.Path,
    zip_sha256: str, test_source_commit: str, unity_editor: pathlib.Path,
    scratch_root: pathlib.Path, attempt_dir: pathlib.Path, attempt_num: int,
    wsl2_distro: str,
) -> tuple[int, list[str], dict[str, object]]:
    distro = str(item["distro"])
    expected_rmw = str(item.get("rmw") or "rmw_fastrtps_cpp")
    rmw_env, unset_env = rmw_env_override(expected_rmw)
    host_template = r2fu_root / "tests" / "UnityTestHost"
    probe_dir = host_template / "Probes" / "ReleaseFeatures"
    host_dir = scratch_root / "h" / f"{distro}-linux"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    ti = ensure_prepared_host(
        host_template=host_template, host_dir=host_dir, zip_path=zip_path,
        zip_sha256=zip_sha256, test_source_commit=test_source_commit, log_path=attempt_dir / "prepare.log",
    )
    sha_err = verify_reported_zip_sha256(ti.get("zipSha256"), zip_sha256, label="Unity Linux Actions test-input.json")
    if sha_err:
        return 4, [], {"error": sha_err, "testInput": ti}
    copied = copy_probe_sources(probe_dir, host_dir)
    players: dict[str, object] = {}
    last_cmd: list[str] = []
    rmw_tag = expected_rmw.replace("rmw_", "").replace("_cpp", "")
    try:
        for backend in ("mono", "il2cpp"):
            out_exe = scratch_root / "apl" / distro / rmw_tag / backend / f"a{attempt_num}" / "Probe.x86_64"
            brc, last_cmd = build_action_player(
                unity_editor=unity_editor, host_dir=host_dir, out_exe=out_exe,
                target="linux", backend=backend, attempt_dir=attempt_dir, env=rmw_env, unset_env=unset_env,
            )
            if brc != 0 or not out_exe.is_file():
                return (brc if brc != 0 else 1), last_cmd, {"editMode": "skipped (linux target)", "failedBackend": backend}
            r_log = attempt_dir / f"run-linux-{backend}.log"
            script = write_lf_script(
                out_exe.parent / f"run-{backend}.sh",
                build_wsl_isolated_player_script(
                    exe_wsl=win_to_wsl_path(wsl2_distro, out_exe),
                    log_wsl=win_to_wsl_path(wsl2_distro, r_log),
                    rmw=expected_rmw, domain_id=45, extra_args=["-rvActionMode", "self"],
                ),
            )
            rc = run_cmd(
                ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, script)],
                attempt_dir / f"run-linux-{backend}-driver.log", cwd=out_exe.parent, timeout_seconds=180,
            )
            txt = r_log.read_text(encoding="utf-8", errors="ignore") if r_log.is_file() else ""
            rmw_ok, seen, rmw_err = verify_rmw_in_log_text(txt, expected_rmw, label=r_log.name)
            linux_err = validate_linux_log(txt)
            found = {m: (m in txt) for m in EXPECTED_SELF_MARKERS}
            players[backend] = {"exitCode": rc, "markers": found, "observedRmw": seen}
            if linux_err:
                players[backend]["error"] = linux_err
                return (rc if rc != 0 else 3), last_cmd, {"editMode": "skipped (linux target)", "players": players}
            if not rmw_ok:
                players[backend]["error"] = rmw_err
                return (rc if rc != 0 else 2), last_cmd, {"editMode": "skipped (linux target)", "players": players}
            if rc != 0 or not all(found.values()):
                return (rc if rc != 0 else 1), last_cmd, {"editMode": "skipped (linux target)", "players": players}
        return 0, last_cmd, {"editMode": "skipped (linux target)", "players": players}
    finally:
        cleanup_probe_sources(copied)


def run_rclpy_action_interop_linux(
    item: dict[str, object], *, r2fu_root: pathlib.Path, zip_path: pathlib.Path,
    scratch_root: pathlib.Path, attempt_dir: pathlib.Path, attempt_num: int,
    attempt_log: pathlib.Path, wsl2_distro: str,
) -> tuple[int, list[str], dict[str, object]]:
    distro = str(item["distro"])
    expected_rmw = str(item.get("rmw") or "rmw_fastrtps_cpp")
    interop_src = r2fu_root / "tests" / "UnityTestHost" / "Probes" / "ReleaseFeatures" / "Interop"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    work = scratch_root / "ipl" / distro / f"a{attempt_num}"
    if work.exists():
        shutil.rmtree(work)
    ext, proj = work / "z", work / "cs"
    proj.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(ext)
    plugins = ext / "Ros2ForUnity" / "Plugins"
    native_dir = plugins / "Linux" / "x86_64"
    (proj / "RVInterop.csproj").write_text(build_linux_interop_csproj(plugins), encoding="utf-8")
    shutil.copy2(interop_src / "Program.cs", proj / "Program.cs")
    proj_wsl = win_to_wsl_path(wsl2_distro, proj)
    build_sh = write_lf_script(
        work / "build_interop.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        f"cd {shlex.quote(proj_wsl)}\n"
        "exec dotnet build RVInterop.csproj -c Release\n",
    )
    brc = run_cmd(
        ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, build_sh)],
        attempt_dir / "dotnet-build.log", cwd=proj, timeout_seconds=300,
    )
    if brc != 0:
        return brc, ["dotnet", "build"], {"error": "Linux interop dotnet build failed"}
    out_dir = proj / "bin" / "Release" / "net8.0"
    for entry in native_dir.iterdir():
        dst = out_dir / entry.name
        if entry.is_file():
            shutil.copy2(entry, dst)
        elif entry.is_dir():
            shutil.copytree(entry, dst, dirs_exist_ok=True)
    out_wsl = win_to_wsl_path(wsl2_distro, out_dir)
    share_wsl = win_to_wsl_path(wsl2_distro, ext / "StreamingAssets" / "Ros2ForUnity")
    py_wsl = win_to_wsl_path(wsl2_distro, interop_src / "rclpy_action.py")
    stamp = int(time.time())
    domain_id = 46

    def cs_script(name: str, mode: str, act: str, ready_wsl: str = "") -> pathlib.Path:
        arg_ready = f" {shlex.quote(ready_wsl)}" if ready_wsl else ""
        return write_lf_script(
            work / name,
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            f"exec env -i HOME=/tmp PATH={WSL_CLEAN_PATH} "
            f"LD_LIBRARY_PATH={shlex.quote(out_wsl)} AMENT_PREFIX_PATH={shlex.quote(share_wsl)} "
            f"RMW_IMPLEMENTATION={shlex.quote(expected_rmw)} ROS_DOMAIN_ID={domain_id} ROS2CS_SKIP_ENV_CHECK=1 "
            f"dotnet {shlex.quote(out_wsl + '/RVInterop.dll')} {shlex.quote(mode)} {shlex.quote(act)}{arg_ready}\n",
        )

    def py_script(name: str, mode: str, act: str, ready_wsl: str = "") -> pathlib.Path:
        args = [mode, act, *([ready_wsl] if ready_wsl else [])]
        return write_lf_script(
            work / name,
            build_wsl_ros_python_script(distro=distro, rmw=expected_rmw, domain_id=domain_id, py_wsl=py_wsl, args=args),
        )

    wait_for_idle_toolchain()
    # Direction A: C# client <-> rclpy server
    act_a, ready_a = f"/rv_lc2p_{distro}_{stamp}", work / "ready_a"
    py_sh_a = py_script("py_a.sh", "server", act_a, win_to_wsl_path(wsl2_distro, ready_a))
    cs_sh_a = cs_script("cs_a.sh", "client", act_a)
    py_log_a, cs_log_a = attempt_dir / "cs-client-py-server.py.log", attempt_dir / "cs-client-py-server.cs.log"
    rc_cs_a: int | None = None
    rc_py_a: int | None = None
    err_a: str | None = None
    timed_out_a = False
    with py_log_a.open("w", encoding="utf-8") as plf:
        py_proc = subprocess.Popen(
            ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, py_sh_a)],
            stdout=plf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs(),
        )
        try:
            err_a = wait_ready_file(ready_a, py_proc, "WSL2 rclpy server")
            if err_a is None:
                rc_cs_a = run_cmd(["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, cs_sh_a)],
                                  cs_log_a, cwd=work, timeout_seconds=90)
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
        and "CS_CLIENT_RCLPY_SERVER_CANCEL_PASS" in txt_cs_a and "RCLPY_SERVER_DONE" in txt_py_a
    )
    dir_a: dict[str, object] = {
        "rcCs": rc_cs_a, "rcPy": rc_py_a, "csLog": str(cs_log_a), "pyLog": str(py_log_a), "ok": ok_a,
    }
    if timed_out_a:
        dir_a["serverTimedOut"] = True
    if err_a is not None:
        dir_a["error"] = err_a

    # Direction B: rclpy client <-> C# server
    act_b, ready_b = f"/rv_lp2c_{distro}_{stamp}", work / "ready_b"
    cs_sh_b = cs_script("cs_b.sh", "server", act_b, win_to_wsl_path(wsl2_distro, ready_b))
    py_sh_b = py_script("py_b.sh", "client", act_b)
    cs_log_b, py_log_b = attempt_dir / "py-client-cs-server.cs.log", attempt_dir / "py-client-cs-server.py.log"
    rc_cs_b: int | None = None
    rc_py_b: int | None = None
    err_b: str | None = None
    timed_out_b = False
    with cs_log_b.open("w", encoding="utf-8") as clf:
        cs_proc = subprocess.Popen(
            ["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, cs_sh_b)],
            stdout=clf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs(),
        )
        try:
            err_b = wait_ready_file(ready_b, cs_proc, "WSL2 C# server", timeout_s=30)
            if err_b is None:
                rc_py_b = run_cmd(["wsl.exe", "-d", wsl2_distro, "-e", "bash", win_to_wsl_path(wsl2_distro, py_sh_b)],
                                  py_log_b, cwd=work, timeout_seconds=90)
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
        and "RCLPY_CLIENT_CS_SERVER_CANCEL_PASS" in txt_py_b and "CS_SERVER_RCLPY_CLIENT_PASS" in txt_cs_b
    )
    dir_b: dict[str, object] = {
        "rcCs": rc_cs_b, "rcPy": rc_py_b, "csLog": str(cs_log_b), "pyLog": str(py_log_b), "ok": ok_b,
    }
    if timed_out_b:
        dir_b["serverTimedOut"] = True
    if err_b is not None:
        dir_b["error"] = err_b
    summary = {
        "csClientRclpyServer": dir_a,
        "rclpyClientCsServer": dir_b,
        "dotnetTfm": "net8.0 (WSL2 SDK)",
    }
    attempt_log.parent.mkdir(parents=True, exist_ok=True)
    attempt_log.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return (0 if ok_a and ok_b else 1), ["wsl.exe", str(interop_src / "rclpy_action.py")], summary
