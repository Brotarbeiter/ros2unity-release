#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Enforce a maximum line count on tracked code and script files."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
from typing import Iterable, Sequence

DEFAULT_MAX_LINES = 500
DEFAULT_EXTENSIONS = frozenset({".cs", ".c", ".h", ".py", ".ps1", ".sh"})


def normalize_extensions(extensions: Iterable[str]) -> frozenset[str]:
    normalized: set[str] = set()
    for ext in extensions:
        item = ext.strip().lower()
        if not item:
            continue
        if not item.startswith("."):
            item = "." + item
        normalized.add(item)
    return frozenset(normalized)


def count_lines(path: Path) -> int:
    return len(path.read_bytes().splitlines())


def list_git_files(repo_root: Path, include_untracked: bool = False) -> list[Path]:
    cmd = ["git", "-C", str(repo_root), "ls-files", "-z"]
    if include_untracked:
        cmd.extend(["--cached", "--others", "--exclude-standard"])
    proc = subprocess.run(cmd, check=True, capture_output=True)
    raw_entries = [entry for entry in proc.stdout.split(b"\x00") if entry]
    return [Path(entry.decode("utf-8")) for entry in raw_entries]


def check_repository(
    repo_root: Path,
    max_lines: int = DEFAULT_MAX_LINES,
    extensions: frozenset[str] = DEFAULT_EXTENSIONS,
    include_untracked: bool = False,
    explicit_paths: Sequence[Path] | None = None,
) -> tuple[int, int, list[tuple[int, str]]]:
    if max_lines < 1:
        raise ValueError(f"max_lines must be >= 1, got {max_lines}")

    rel_paths = list(explicit_paths) if explicit_paths else list_git_files(repo_root, include_untracked=include_untracked)
    checked = 0
    max_observed = 0
    violations: list[tuple[int, str]] = []

    for rel_path in rel_paths:
        if rel_path.suffix.lower() not in extensions:
            continue
        full_path = rel_path if rel_path.is_absolute() else repo_root / rel_path
        if full_path.is_symlink() or not full_path.is_file():
            continue

        line_count = count_lines(full_path)
        checked += 1
        if line_count > max_observed:
            max_observed = line_count
        if line_count > max_lines:
            display = rel_path.as_posix() if not rel_path.is_absolute() else full_path.as_posix()
            violations.append((line_count, display))

    violations.sort(key=lambda item: (-item[0], item[1]))
    return checked, max_observed, violations


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fail if any tracked code or script file exceeds the line limit."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root directory (default: parent of Scripts/).",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=DEFAULT_MAX_LINES,
        help=f"Maximum allowed lines per file (default: {DEFAULT_MAX_LINES}).",
    )
    parser.add_argument(
        "--extensions",
        nargs="+",
        default=sorted(DEFAULT_EXTENSIONS),
        help="File extensions to check (case-insensitive).",
    )
    parser.add_argument(
        "--include-untracked",
        action="store_true",
        help="Also check untracked non-ignored files in the working tree.",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="Optional explicit file paths to check instead of enumerating via git.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    extensions = normalize_extensions(args.extensions)
    try:
        checked, max_observed, violations = check_repository(
            repo_root=args.repo_root.resolve(),
            max_lines=args.max_lines,
            extensions=extensions,
            include_untracked=args.include_untracked,
            explicit_paths=args.paths or None,
        )
    except (ValueError, subprocess.CalledProcessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if checked == 0:
        print("ERROR: no matching code or script files were checked.", file=sys.stderr)
        return 2

    if violations:
        print(
            f"FAIL: {len(violations)} file(s) exceed the {args.max_lines}-line limit "
            f"(checked {checked} files):",
            file=sys.stderr,
        )
        for line_count, display in violations:
            print(f"  {line_count:>5}  {display}", file=sys.stderr)
        return 1

    print(f"PASS: checked {checked} code/script files (max {max_observed} lines <= {args.max_lines}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
