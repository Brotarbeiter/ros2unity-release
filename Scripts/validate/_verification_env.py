#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Toolchain idle polling, PE Unity version probing, RMW env pinning, and log verification helpers."""

from __future__ import annotations

import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT / "smoke") not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT / "smoke"))
from _smoke_editor_helpers import unity_version as path_unity_version  # noqa: E402

FOREIGN_PROC_NAMES = ("Runner.Worker.exe", "Unity.exe", "cl.exe", "ninja.exe", "cmake.exe", "rmw_zenohd.exe")
STALE_RMW_ENV_VARS = ("CYCLONEDDS_URI", "ZENOH_ROUTER_CONFIG_URI", "ZENOH_SESSION_CONFIG_URI")
_RMW_LOG_RE = re.compile(r"\bRMW:\s*([A-Za-z0-9_]+)")


def list_active_processes(names: tuple[str, ...] = FOREIGN_PROC_NAMES) -> list[tuple[str, str]]:
    """Return active (imageName, pid) pairs on Windows matching any name in `names`."""
    if os.name != "nt":
        return []
    proc = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=False)
    matches: list[tuple[str, str]] = []
    wanted = set(names)
    for line in proc.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0] in wanted:
            matches.append((parts[0], parts[1]))
    return matches


def list_process_tree_pids(root_pid: int) -> set[str]:
    """Return `root_pid` and all currently alive descendant PIDs as strings."""
    if os.name != "nt":
        return {str(root_pid)}
    proc = subprocess.run(
        [
            "powershell", "-NoProfile", "-NonInteractive", "-Command",
            "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId),$($_.ParentProcessId)\" }",
        ],
        capture_output=True, text=True, check=False, timeout=30,
    )
    children: dict[int, list[int]] = {}
    for line in (proc.stdout or "").splitlines():
        parts = line.strip().split(",")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    seen: set[int] = {root_pid}
    stack = [root_pid]
    while stack:
        current = stack.pop()
        for child in children.get(current, ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return {str(pid) for pid in seen}


def wait_for_idle_toolchain(
    poll_seconds: float = 5.0,
    max_wait_seconds: float = 600.0,
    ignored_tree_root_pids: tuple[int, ...] = (),
) -> None:
    """Wait until no external CI runner, Unity, compiler, or Zenoh processes are active; never kill them."""
    if os.name != "nt":
        return
    deadline = time.monotonic() + max_wait_seconds
    while True:
        active = list_active_processes()
        if active and ignored_tree_root_pids:
            ignored_pids: set[str] = set()
            for root_pid in ignored_tree_root_pids:
                ignored_pids.update(list_process_tree_pids(root_pid))
            active = [(name, pid) for name, pid in active if pid not in ignored_pids]
        if not active:
            return
        names = sorted({name for name, _ in active})
        if time.monotonic() > deadline:
            raise RuntimeError(f"Timed out waiting for active processes to finish: {names}")
        print(f"Waiting for active process(es): {names}", flush=True)
        time.sleep(poll_seconds)


class RunnerOverlapWatcher:
    """Polls for GitHub Actions Runner.Worker.exe starting mid-attempt without disturbing it."""

    def __init__(self, interval_seconds: float = 2.0) -> None:
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.seen_pids: set[str] = set()

    def _poll(self) -> None:
        while not self._stop.is_set():
            for name, pid in list_active_processes(("Runner.Worker.exe",)):
                if pid not in self.seen_pids:
                    self.seen_pids.add(pid)
                    print(f"WARNING: detected concurrent {name} (PID {pid}) during attempt", flush=True)
            self._stop.wait(self._interval)

    def __enter__(self) -> "RunnerOverlapWatcher":
        if os.name == "nt":
            self._thread = threading.Thread(target=self._poll, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


def detect_actual_unity_version(unity_editor: pathlib.Path, *, allow_path_fallback: bool = False) -> str:
    """Read the real Unity Editor product version from PE metadata on Windows."""
    full = unity_editor.resolve()
    if os.name != "nt":
        return path_unity_version(full)
    if not full.is_file():
        if allow_path_fallback:
            return path_unity_version(full)
        raise RuntimeError(f"Unity Editor executable not found: '{full}'")
    env = os.environ.copy()
    env["R2FU_UNITY_EXE"] = str(full)
    proc = subprocess.run(
        [
            "powershell", "-NoProfile", "-NonInteractive", "-Command",
            "[System.Diagnostics.FileVersionInfo]::GetVersionInfo($env:R2FU_UNITY_EXE).ProductVersion",
        ],
        capture_output=True, text=True, env=env, check=False,
    )
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        raise RuntimeError(f"Failed to read Unity Editor product version from '{full}' (rc={proc.returncode}): {proc.stderr.strip()}")
    return raw.split("_", 1)[0].strip()


def rmw_env_override(rmw: str | None) -> tuple[dict[str, str], tuple[str, ...]]:
    """Pin RMW_IMPLEMENTATION explicitly and always clear inherited RMW-specific env vars."""
    selected = (rmw or "rmw_fastrtps_cpp").strip()
    return {"RMW_IMPLEMENTATION": selected}, STALE_RMW_ENV_VARS


def apply_env_overrides(
    base_env: dict[str, str],
    env: dict[str, str] | None = None,
    unset_env: tuple[str, ...] = (),
) -> dict[str, str]:
    full_env = dict(base_env)
    for key in unset_env:
        full_env.pop(key, None)
    if env:
        full_env.update(env)
    return full_env


def verify_rmw_in_log_text(text: str, expected_rmw: str, *, label: str, require_present: bool = True) -> tuple[bool, list[str], str | None]:
    """Verify every logged `RMW: <impl>` line matches `expected_rmw`."""
    observed = sorted(set(_RMW_LOG_RE.findall(text)))
    if not observed:
        if require_present:
            return False, observed, f"{label}: missing 'RMW: {expected_rmw}' log entry."
        return True, observed, None
    wrong = [rmw for rmw in observed if rmw != expected_rmw]
    if wrong:
        return False, observed, f"{label}: RMW mismatch (observed={observed}, expected={expected_rmw})."
    return True, observed, None


def verify_reported_zip_sha256(reported: object, expected_zip_sha256: str, *, label: str) -> str | None:
    """Return an error message if a downstream report is missing or disagrees on zipSha256."""
    actual = str(reported or "").strip().lower()
    expected = expected_zip_sha256.strip().lower()
    if len(actual) != 64:
        return f"{label}: missing or invalid reported zipSha256 ({actual or 'missing'})."
    if actual != expected:
        return f"{label}: reported zipSha256 mismatch (reported={actual}, expected={expected})."
    return None


def popen_session_kwargs() -> dict[str, object]:
    """Start child processes in their own group on POSIX so tree termination stays isolated."""
    return {} if os.name == "nt" else {"start_new_session": True}


def terminate_process_tree(proc: subprocess.Popen[object]) -> None:
    """Force-terminate only the process tree rooted at `proc.pid`."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True, text=True, check=False, timeout=15,
        )
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def finish_interop_server(
    proc: subprocess.Popen[object], *, client_rc: int, timeout_s: float = 45.0,
) -> tuple[int, bool]:
    """Terminate a peer server immediately on client failure; otherwise wait and map timeout to 124."""
    if client_rc != 0:
        if proc.poll() is None:
            terminate_process_tree(proc)
        rc = proc.returncode
        return (-1 if rc is None else int(rc)), False
    try:
        return int(proc.wait(timeout=timeout_s)), False
    except subprocess.TimeoutExpired:
        terminate_process_tree(proc)
        return 124, True
