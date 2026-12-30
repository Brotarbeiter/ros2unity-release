#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Load every Windows *_native.dll from a packaged R2FU runtime ZIP in an isolated process."""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r2fu_zip import checked_zip, member_blocks  # noqa: E402


NATIVE_PREFIX = "Ros2ForUnity/Plugins/Windows/x86_64/"
DEFAULT_TIMEOUT_SECONDS = 120

_CHILD_PROBE = r"""
import ctypes
import json
import pathlib
import sys

plugin_dir = pathlib.Path(sys.argv[1])
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR = 0x00000100
LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
SEARCH_FLAGS = LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32

kernel32.SetDefaultDllDirectories.argtypes = [ctypes.c_uint32]
kernel32.SetDefaultDllDirectories.restype = ctypes.c_int
kernel32.LoadLibraryExW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32]
kernel32.LoadLibraryExW.restype = ctypes.c_void_p

if not kernel32.SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32):
    err = ctypes.get_last_error()
    raise SystemExit(f"SetDefaultDllDirectories failed ({err}): {ctypes.FormatError(err)}")

targets = sorted(p for p in plugin_dir.iterdir() if p.is_file() and p.name.lower().endswith("_native.dll"))
failures = []
for dll in targets:
    ctypes.set_last_error(0)
    handle = kernel32.LoadLibraryExW(str(dll), None, SEARCH_FLAGS)
    if not handle:
        err = ctypes.get_last_error()
        failures.append({"name": dll.name, "errorCode": err, "errorMessage": ctypes.FormatError(err)})

print(json.dumps({"checked": len(targets), "failed": len(failures), "failures": failures}))
"""


def _isolated_env(plugin_dir: pathlib.Path) -> dict[str, str]:
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    system32 = str(pathlib.Path(system_root) / "System32")
    env = {
        "SystemRoot": system_root,
        "WINDIR": system_root,
        "PATH": f"{plugin_dir};{system32}",
    }
    for key in ("TEMP", "TMP"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def _extract_native_dlls(zip_path: pathlib.Path, destination: pathlib.Path) -> int:
    count = 0
    seen: set[str] = set()
    try:
        with checked_zip(zip_path) as (archive, members):
            for name, entry in members.items():
                if entry.is_dir() or not name.startswith(NATIVE_PREFIX) or not name.lower().endswith(".dll"):
                    continue
                relative = name[len(NATIVE_PREFIX):]
                if "/" in relative:
                    continue
                key = relative.lower()
                if key in seen:
                    raise RuntimeError(f"Duplicate native DLL entry in '{zip_path}': {relative}")
                seen.add(key)
                target = destination / relative
                with target.open("xb") as output:
                    for block in member_blocks(archive, entry):
                        output.write(block)
                count += 1
    except (OSError, zipfile.BadZipFile) as error:
        raise RuntimeError(f"Cannot read Windows runtime ZIP '{zip_path}': {error}") from error
    return count


def verify_native_dll_loads(
    zip_path: pathlib.Path, *, timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
) -> dict[str, object]:
    """Extract Plugins/Windows/x86_64/*.dll and load every *_native.dll in isolation."""
    if os.name != "nt":
        raise RuntimeError("Native DLL load verification requires Windows.")
    zip_path = zip_path.resolve()
    with tempfile.TemporaryDirectory(prefix="r2fu-native-load-") as directory:
        plugin_dir = pathlib.Path(directory)
        dll_count = _extract_native_dlls(zip_path, plugin_dir)
        if dll_count == 0:
            raise RuntimeError(f"No native Windows DLLs found under '{NATIVE_PREFIX}' in '{zip_path}'.")
        try:
            completed = subprocess.run(
                [sys.executable, "-c", _CHILD_PROBE, str(plugin_dir)],
                cwd=str(plugin_dir),
                env=_isolated_env(plugin_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError(
                f"Native DLL load probe timed out after {timeout_seconds}s for '{zip_path}'."
            ) from error
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise RuntimeError(
                f"Native DLL load probe failed (exit {completed.returncode}) for '{zip_path}': {detail}"
            )
        try:
            report = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"Native DLL load probe returned invalid JSON for '{zip_path}': {error}") from error

    checked = report.get("checked")
    failures = report.get("failures")
    if not isinstance(checked, int) or checked <= 0 or not isinstance(failures, list):
        raise RuntimeError(f"No *_native.dll files were loaded from '{zip_path}': {report!r}")
    if failures:
        shown = "\n".join(
            f"  - {item['name']}: WinError {item['errorCode']}: {item['errorMessage']}"
            for item in failures[:20]
        )
        suffix = f"\n  ... and {len(failures) - 20} more" if len(failures) > 20 else ""
        raise RuntimeError(
            f"Native DLL load check failed for {len(failures)}/{checked} *_native.dll file(s) in '{zip_path}':\n"
            f"{shown}{suffix}"
        )
    return {"checked": checked, "failed": 0, "nativeDllCount": dll_count}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=pathlib.Path, required=True, help="Windows runtime ZIP to check.")
    parser.add_argument("--timeout-seconds", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    args = parser.parse_args(argv)
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    result = verify_native_dll_loads(args.zip, timeout_seconds=args.timeout_seconds)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
