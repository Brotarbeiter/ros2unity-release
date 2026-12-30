#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Pure planning, admission-control, and source-check helpers for the Windows release matrix."""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import pathlib
import subprocess

REQUIRED_ROS_DISTROS = ("humble", "jazzy", "lyrical")
BYTES_PER_GIB = 1024 ** 3
DEFAULT_DISK_RESERVE_GIB = 16
DEFAULT_DISK_GIB_PER_CHILD = 40


@dataclass(frozen=True)
class DistroPaths:
    """Own every source and output path used by one matrix child process."""

    ros_distro: str
    r2fu_worktree: pathlib.Path
    ros2cs_worktree: pathlib.Path
    validation_root: pathlib.Path
    asset_dir: pathlib.Path


@dataclass(frozen=True)
class ChildResult:
    """Outcome and retained log location for one complete distro release ladder."""

    paths: DistroPaths
    command: tuple[str, ...]
    log_path: pathlib.Path
    returncode: int


def resolve_run_root(workspace_root: pathlib.Path, requested_root: pathlib.Path) -> pathlib.Path:
    """Resolve one matrix run root and reject every path outside the workspace build scratch area."""
    workspace_root = workspace_root.resolve()
    build_root = (workspace_root / ".build").resolve()
    candidate = requested_root.resolve() if requested_root.is_absolute() else (workspace_root / requested_root).resolve()
    try:
        candidate.relative_to(build_root)
    except ValueError as error:
        raise RuntimeError(f"Matrix run root must stay below '{build_root}', got '{candidate}'.") from error
    if candidate == build_root:
        raise RuntimeError(f"Matrix run root must be a child of '{build_root}', not the build root itself.")
    return candidate



def worker_plan(*, total_workers: int, requested_concurrency: int) -> tuple[int, int]:
    """Return active distro-child count and per-child native worker limit without exceeding the total budget."""
    if total_workers < 1:
        raise ValueError("total worker budget must be positive.")
    if requested_concurrency < 1:
        raise ValueError("requested child concurrency must be positive.")

    active_children = min(total_workers, requested_concurrency, len(REQUIRED_ROS_DISTROS))
    return active_children, total_workers // active_children


def disk_limited_concurrency(
    *,
    free_bytes: int,
    requested_concurrency: int,
    reserve_gib: int,
    gib_per_child: int,
) -> int:
    """Cap concurrent full-distro children so each one has a fixed disk budget plus a workspace reserve."""
    if free_bytes < 0:
        raise ValueError("free disk capacity cannot be negative.")
    if requested_concurrency < 1:
        raise ValueError("requested child concurrency must be positive.")
    if reserve_gib < 0:
        raise ValueError("disk reserve must not be negative.")
    if gib_per_child < 1:
        raise ValueError("disk capacity per child must be positive.")

    reserve_bytes = reserve_gib * BYTES_PER_GIB
    per_child_bytes = gib_per_child * BYTES_PER_GIB
    available_child_slots = (free_bytes - reserve_bytes) // per_child_bytes
    if available_child_slots < 1:
        required_bytes = reserve_bytes + per_child_bytes
        raise RuntimeError(
            "insufficient free disk for one R2FU release child: "
            f"available={free_bytes / BYTES_PER_GIB:.1f} GiB, "
            f"required={required_bytes / BYTES_PER_GIB:.1f} GiB "
            f"({reserve_gib} GiB reserve + {gib_per_child} GiB child budget)."
        )
    return min(requested_concurrency, len(REQUIRED_ROS_DISTROS), int(available_child_slots))



def git_text(repo: pathlib.Path, *args: str) -> str:
    """Read one git value with a source-specific diagnostic if the release preflight cannot continue."""
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(f"git {' '.join(args)} failed in '{repo}': {detail}")
    return completed.stdout.strip()


def validate_release_sources(
    *,
    ros2cs_repo: pathlib.Path,
    r2fu_repo: pathlib.Path,
    release_tag: str,
) -> dict[str, str]:
    """Require clean canonical sources and one locally resolvable tag before creating disposable worktrees."""
    commits: dict[str, str] = {}
    for name, repo in (("ros2cs", ros2cs_repo), ("ros2-for-unity", r2fu_repo)):
        if not repo.is_dir():
            raise RuntimeError(f"Release source repository is missing: {repo}")
        status = git_text(repo, "status", "--porcelain")
        if status:
            raise RuntimeError(f"Release source '{name}' has uncommitted changes:\n{status}")
        commits[name] = git_text(repo, "rev-parse", "--verify", f"refs/tags/{release_tag}^{{commit}}")
    return commits


def default_run_root(root: pathlib.Path) -> pathlib.Path:
    """Create a descriptive, collision-resistant matrix root below the workspace build scratch directory."""
    run_id = dt.datetime.now().strftime("%y%m%d%H%M%S")
    return root / ".build" / "r2fu-release-matrix" / run_id


def plan_distro_paths(run_root: pathlib.Path, ros_distro: str) -> DistroPaths:
    """Derive descriptive, non-overlapping worktree and staging paths for one supported ROS distro."""
    if ros_distro not in REQUIRED_ROS_DISTROS:
        raise ValueError(f"Unsupported ROS distro for release matrix: {ros_distro}")

    distro_root = run_root / ros_distro
    r2fu_worktree = distro_root / "ros2-for-unity"
    return DistroPaths(
        ros_distro=ros_distro,
        r2fu_worktree=r2fu_worktree,
        ros2cs_worktree=distro_root / "ros2cs",
        validation_root=distro_root,
        asset_dir=r2fu_worktree / "install" / "asset" / "Ros2ForUnity",
    )



def worktree_commands(
    *,
    ros2cs_repo: pathlib.Path,
    r2fu_repo: pathlib.Path,
    paths: DistroPaths,
    release_tag: str,
) -> list[list[str]]:
    """Return the tagged worktree and junction commands required for one distro child."""
    return [
        [
            "git", "-C", str(ros2cs_repo), "worktree", "add", "--detach",
            str(paths.ros2cs_worktree), release_tag,
        ],
        [
            "git", "-C", str(r2fu_repo), "worktree", "add", "--detach",
            str(paths.r2fu_worktree), release_tag,
        ],
        [
            "cmd", "/d", "/c", "mklink", "/J",
            str(paths.r2fu_worktree / "src" / "ros2cs"), str(paths.ros2cs_worktree),
        ],
    ]


