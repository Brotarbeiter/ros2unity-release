#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Strict git worktree/checkout provenance verification and WSL2 rclpy dependency preflight."""

from __future__ import annotations

import hashlib
import os
import pathlib
import re
import subprocess
import sys

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT / "validate") not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT / "validate"))
from _verification_ledger import sha256_file  # noqa: E402
from _verification_wsl_actions import win_to_wsl_path, write_lf_script  # noqa: E402

_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
WSL_RCLPY_DEPS = (
    ("rclpy", "rclpy"),
    ("example_interfaces.action", "example-interfaces"),
    ("std_msgs", "std-msgs"),
)


def _norm_path(path: pathlib.Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _exact_git_toplevel(repo: pathlib.Path) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        return False
    top = proc.stdout.strip()
    if not top:
        return False
    return _norm_path(pathlib.Path(top)) == _norm_path(repo)


def git_fingerprint(repo: pathlib.Path) -> str:
    """Return HEAD SHA (+ dirty content hash) for exact git repository roots; fail otherwise."""
    repo = repo.resolve()
    if not _exact_git_toplevel(repo):
        raise RuntimeError(
            f"Cannot determine source commit for '{repo}': directory is not a git repository root. "
            "Use 'git worktree add --detach' instead of a plain archive directory."
        )
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    sha = head.stdout.strip().lower()
    if head.returncode != 0 or not _HEX40_RE.match(sha):
        raise RuntimeError(f"Failed to resolve HEAD commit for git repository '{repo}': {head.stderr.strip()}")
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, check=False)
    if status.returncode != 0:
        raise RuntimeError(f"Failed to query git status for '{repo}': {status.stderr.strip()}")
    if not status.stdout.strip():
        return sha
    digest = hashlib.sha256()
    diff = subprocess.run(["git", "-C", str(repo), "diff", "HEAD"], capture_output=True, check=False)
    digest.update(b"DIFF\0")
    digest.update(diff.stdout or b"")
    untracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
        capture_output=True, text=True, check=False,
    )
    for rel in sorted(line.strip() for line in (untracked.stdout or "").splitlines() if line.strip()):
        if "__pycache__/" in rel.replace("\\", "/") or rel.endswith(".pyc"):
            continue
        digest.update(f"UNTRACKED\0{rel}\0".encode("utf-8"))
        full = repo / rel
        if full.is_file():
            digest.update(sha256_file(full).encode("ascii"))
    return f"{sha}-dirty-{digest.hexdigest()[:12]}"


def build_wsl2_rclpy_preflight_script(distro: str) -> str:
    """Build a bash script that verifies required ROS 2 Python imports under /opt/ros/<distro>."""
    py_body = (
        "import importlib, sys\n"
        f"deps = {list(WSL_RCLPY_DEPS)!r}\n"
        "missing = []\n"
        "for mod, pkg in deps:\n"
        "    try:\n"
        "        importlib.import_module(mod)\n"
        "    except Exception:\n"
        "        missing.append((mod, pkg))\n"
        "if missing:\n"
        "    print('MISSING=' + ','.join(f'{m}:{p}' for m, p in missing))\n"
        "    sys.exit(1)\n"
        "print('OK')\n"
    )
    return (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "set +u\n"
        f"source /opt/ros/{distro}/setup.bash\n"
        "set -u\n"
        "exec python3 - <<'PY'\n"
        f"{py_body}"
        "PY\n"
    )


def check_wsl2_rclpy_dependencies(
    *,
    selected_items: list[dict[str, object]],
    skips: dict[str, str],
    wsl2_distro: str,
    scratch_root: pathlib.Path,
) -> None:
    """Verify required Python packages inside WSL2 before running any Linux rclpy interop items."""
    distros = sorted({
        str(item["distro"])
        for item in selected_items
        if str(item["id"]) not in skips
        and item.get("platform") == "ubuntu_wsl2_x86_64"
        and item.get("kind") in ("rclpy_action_interop", "player_rclpy_action_interop")
    })
    if not distros:
        return
    for distro in distros:
        script = write_lf_script(
            scratch_root / "preflight" / f"check_rclpy_{distro}.sh",
            build_wsl2_rclpy_preflight_script(distro),
        )
        script_wsl = win_to_wsl_path(wsl2_distro, script)
        proc = subprocess.run(
            ["wsl.exe", "-d", wsl2_distro, "-e", "bash", script_wsl],
            capture_output=True, text=True, check=False, timeout=60,
        )
        if proc.returncode != 0:
            raw = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            missing_pkgs: list[str] = []
            missing_mods: list[str] = []
            for line in raw.splitlines():
                if line.startswith("MISSING="):
                    for pair in line[len("MISSING="):].split(","):
                        if ":" in pair:
                            mod, pkg = pair.split(":", 1)
                            missing_mods.append(mod)
                            missing_pkgs.append(f"ros-{distro}-{pkg}")
            if missing_pkgs:
                raise RuntimeError(
                    f"WSL2 ({wsl2_distro}, ROS {distro}) is missing required Python module(s) for Linux rclpy "
                    f"interop: {', '.join(missing_mods)}. Install manually before running: "
                    f"wsl.exe -d {wsl2_distro} -u root -e apt-get install -y {' '.join(missing_pkgs)}"
                )
            raise RuntimeError(
                f"WSL2 ({wsl2_distro}, ROS {distro}) rclpy dependency preflight failed (exit={proc.returncode}): {raw}"
            )
