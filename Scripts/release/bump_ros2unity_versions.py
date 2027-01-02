#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0
#
# Purpose: Synchronize ros2cs and ros2-for-unity release references.
# Usage:
#   python .\Scripts\release\bump_ros2unity_versions.py \
#     --ros2cs-version v0.7.0 \
#     --r2fu-version v0.7.0
#
# This script edits documentation and reproducible dependency pins only. It does
# not create git commits, tags, GitHub releases, or artifact uploads.

"""Synchronize ros2cs and ros2-for-unity release references."""

from __future__ import annotations

import argparse
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path


EXIT_SUCCESS = 0
WORKSPACE_ROOT_PARENT_DEPTH = 2
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
RELEASE_TAG_PATTERN = r"v\d+\.\d+\.\d+(?:-[A-Za-z0-9_.-]+)?"
RELEASE_TAG_RE = re.compile(rf"^{RELEASE_TAG_PATTERN}$")


@dataclass
class PlannedChange:
    """Records one file update planned or written by the script."""

    path: Path
    action: str


class VersionSync:
    """Coordinates release-reference edits across both repositories."""

    def __init__(
        self,
        workspace_root: Path,
        ros2cs_version: str,
        r2fu_version: str,
        ros2cs_sha: str,
        dry_run: bool,
    ) -> None:
        self.workspace_root = workspace_root
        self.ros2cs_root = self.source_repo("ros2cs")
        self.r2fu_root = self.source_repo("ros2-for-unity")
        self.ros2cs_version = ros2cs_version
        self.r2fu_version = r2fu_version
        self.ros2cs_sha = ros2cs_sha
        self.dry_run = dry_run
        self.changes: list[PlannedChange] = []
        self.pending: list[tuple[Path, str]] = []

    def source_repo(self, name: str) -> Path:
        """Return the local checkout path, preferring the release workspace layout."""
        third_party = self.workspace_root / "third-party" / name
        if third_party.exists():
            return third_party
        return self.workspace_root / name

    @property
    def r2fu_semver(self) -> str:
        """Return v-prefixed semantic version from the R2FU release tag."""
        match = re.match(r"^(v\d+\.\d+\.\d+)", self.r2fu_version)
        if not match:
            raise ValueError(f"Cannot parse semantic version from {self.r2fu_version}")
        return match.group(1)

    def rel(self, path: Path) -> str:
        """Format a path relative to the workspace root for console output."""
        return path.relative_to(self.workspace_root).as_posix()

    def read(self, path: Path) -> str:
        """Read a checked UTF-8 text file."""
        with open(self.open_checked(path, os.O_RDONLY), encoding="utf-8") as file:
            return file.read()

    def write_if_changed(self, path: Path, content: str, action: str) -> None:
        """Record a file update when content changes; run() writes it after every edit is planned."""
        original = self.read(path)
        if original == content:
            return
        self.changes.append(PlannedChange(path, action))
        self.pending.append((path, content))

    def write_pending(self) -> None:
        """Write every planned update, or none of them.

        All targets are opened and verified before the first write, so an unwritable or swapped
        target aborts with no file changed. A write that fails later restores the files already
        written from the bytes read through the same handles.
        """
        opened = []
        try:
            for path, content in self.pending:
                file = open(self.open_checked(path, os.O_RDWR), "r+b")
                opened.append((file, file.read(), content.encode("utf-8")))
            written = []
            try:
                for file, original, data in opened:
                    written.append((file, original))
                    self.replace_contents(file, data)
            except BaseException:
                for file, original in written:
                    self.replace_contents(file, original)
                raise
        finally:
            for file, _, _ in opened:
                file.close()

    @staticmethod
    def replace_contents(file, data: bytes) -> None:
        """Replace the whole contents of an open binary file."""
        file.seek(0)
        file.write(data)
        file.truncate()
        file.flush()

    def require_file(self, path: Path) -> os.stat_result:
        """Require a regular file reached without links from its repository root.

        The checkouts can contain links that Git materializes, and reads and writes follow them,
        so a link at the repository root or below it could redirect an edit outside it.
        """
        root = self.ros2cs_root if path.is_relative_to(self.ros2cs_root) else self.r2fu_root
        current = root
        info = None
        for part in ("",) + path.relative_to(root).parts:
            current = current / part if part else current
            try:
                info = os.lstat(current)
            except FileNotFoundError:
                raise FileNotFoundError(f"Missing expected file: {self.rel(path)}") from None
            reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            if stat.S_ISLNK(info.st_mode) or reparse:
                raise ValueError(f"Refusing to follow a link at {self.rel(current)}")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"Expected a regular file with one link: {self.rel(path)}")
        return info

    def open_checked(self, path: Path, flags: int) -> int:
        """Open a checked file and verify that the handle refers to the file that was checked."""
        expected = self.require_file(path)
        descriptor = os.open(path, flags | getattr(os, "O_BINARY", 0))
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
            os.close(descriptor)
            raise ValueError(f"File changed while it was opened: {self.rel(path)}")
        return descriptor

    def replace_exact(self, text: str, old: str, new: str, path: Path, label: str) -> str:
        """Replace at least one exact string, failing when the old value is absent."""
        if old not in text:
            raise ValueError(f"Cannot find {label} in {self.rel(path)}: {old}")
        return text.replace(old, new)

    @staticmethod
    def split_leading_header(text: str) -> tuple[str, str]:
        """Split off a leading HTML comment or blockquote modification log so history stays intact."""
        html_match = re.match(r"\A(\s*<!--.*?-->\s*\n?)", text, flags=re.DOTALL)
        if html_match:
            return html_match.group(1), text[html_match.end() :]
        quote_match = re.match(r"\A((?:[^\n]*\n){0,3}\s*>[^\n]*Modifications[^\n]*\n(?:>[^\n]*\n)*)", text, flags=re.IGNORECASE)
        if quote_match:
            return quote_match.group(1), text[quote_match.end() :]
        return "", text

    def detect_r2fu_release_header(self, text: str, path: Path) -> tuple[str, str]:
        """Read the primary R2FU release label and tag from README.md."""
        match = re.search(
            rf"(?i)(?P<label>Latest source release|Target source release|Target prerelease)[^:\n]*:\s*\[`(?P<tag>{RELEASE_TAG_PATTERN})`\]",
            text,
        )
        if not match:
            raise ValueError(f"Cannot detect current R2FU release tag in {self.rel(path)}")
        return match.group("label"), match.group("tag")

    def detect_r2fu_old_version(self, text: str, path: Path) -> str:
        """Read the current R2FU release or target prerelease tag from README.md."""
        _, tag = self.detect_r2fu_release_header(text, path)
        return tag

    def detect_ros2cs_old_version(self, text: str, path: Path) -> str:
        """Read the current ros2cs release tag from README.md."""
        match = re.search(
            rf"https://github\.com/(?:Brotarbeiter|JianbinLiu-CFLab)/ros2cs\.git\s*\nversion:\s*(?P<tag>{RELEASE_TAG_PATTERN})",
            text,
        )
        if not match:
            match = re.search(rf"version:\s*(?P<tag>{RELEASE_TAG_PATTERN})", text)
        if not match:
            raise ValueError(f"Cannot detect current ros2cs release tag in {self.rel(path)}")
        return match.group("tag")

    def update_ros2cs_readme(self) -> None:
        """Update ros2cs public release references without modifying history or stable baselines."""
        path = self.ros2cs_root / "README.md"
        self.require_file(path)
        text = self.read(path)
        header, body = self.split_leading_header(text)
        old_version = self.detect_ros2cs_old_version(body, path)
        escaped_old = re.escape(old_version)

        body, pin_count = re.subn(
            rf"(https://github\.com/)(?:Brotarbeiter|JianbinLiu-CFLab)(/ros2cs\.git\s*\nversion:\s*){escaped_old}(?=$|\s)",
            rf"\g<1>Brotarbeiter\g<2>{self.ros2cs_version}",
            body,
            count=1,
        )
        if pin_count != 1:
            raise ValueError(f"Expected one ros2cs version pin block in {self.rel(path)}, found {pin_count}")

        body = re.sub(
            rf"(?i)(target\s+prerelease[^`\n]*?)`{escaped_old}`",
            rf"\g<1>`{self.ros2cs_version}`",
            body,
        )

        tag_url_re = re.compile(
            rf"(https://github\.com/)(?:Brotarbeiter|JianbinLiu-CFLab)(/ros2cs/releases/tag/){escaped_old}(?=$|[\s).,])"
        )
        updated_lines = []
        url_updates = 0
        for line in body.splitlines(keepends=True):
            stripped = line.lstrip().lower()
            if stripped.startswith(("- previous:", "- latest stable:")):
                updated_lines.append(line)
                continue
            new_line, count = tag_url_re.subn(rf"\g<1>Brotarbeiter\g<2>{self.ros2cs_version}", line)
            url_updates += count
            updated_lines.append(new_line)
        if url_updates == 0:
            raise ValueError(f"Cannot find ros2cs release URL for {old_version} in {self.rel(path)}")
        body = "".join(updated_lines)
        self.write_if_changed(path, header + body, f"update ros2cs README release tag to {self.ros2cs_version}")

    def update_ros2cs_windows_readme(self) -> None:
        """Update ros2cs Windows release references without touching historical version notes."""
        path = self.ros2cs_root / "README-WINDOWS.md"
        self.require_file(path)
        text = self.read(path)
        header, body = self.split_leading_header(text)
        target_link_re = re.compile(
            rf"(?i)(target\s+(?:prerelease|maintenance release|release)[^:\n]*:\s*)"
            rf"\[`(?P<tag>{RELEASE_TAG_PATTERN})`\]"
            r"\(https://github\.com/(?:Brotarbeiter|JianbinLiu-CFLab)/ros2cs/releases/tag/(?P=tag)\)"
        )
        updated_body, count = target_link_re.subn(
            rf"\g<1>[`{self.ros2cs_version}`]"
            f"(https://github.com/Brotarbeiter/ros2cs/releases/tag/{self.ros2cs_version})",
            body,
            count=1,
        )
        if count == 0:
            legacy_re = re.compile(
                rf"(?i)((?:latest public maintenance release|latest release|target release):\s*`?){RELEASE_TAG_PATTERN}"
            )
            updated_body, count = legacy_re.subn(rf"\g<1>{self.ros2cs_version}", body, count=1)
        if count != 1:
            raise ValueError(f"Cannot detect current ros2cs Windows release tag in {self.rel(path)}")
        self.write_if_changed(path, header + updated_body, f"update ros2cs Windows release tag to {self.ros2cs_version}")

    def update_r2fu_repos_pin(self) -> None:
        """Update the reproducible ros2cs dependency pin used by R2FU builds."""
        path = self.r2fu_root / "ros2cs.repos"
        self.require_file(path)
        text = self.read(path)
        updated, count = re.subn(
            r"(version:\s*)[0-9a-f]{40}",
            rf"\g<1>{self.ros2cs_sha}",
            text,
            count=1,
        )
        if count != 1:
            raise ValueError(f"Expected one ros2cs SHA pin in {self.rel(path)}, found {count}")
        self.write_if_changed(path, updated, f"pin R2FU ros2cs dependency to {self.ros2cs_sha}")

    def update_r2fu_readme(self) -> None:
        """Update R2FU release references across both verification and Releases sections without touching history."""
        path = self.r2fu_root / "README.md"
        self.require_file(path)
        text = self.read(path)
        header, body = self.split_leading_header(text)
        label, old_r2fu = self.detect_r2fu_release_header(body, path)
        is_legacy_latest = label.lower() == "latest source release"
        escaped_old = re.escape(old_r2fu)
        old_r2fu_semver = old_r2fu.split("-jazzy-win64-preview.", maxsplit=1)[0]

        target_bullet_re = re.compile(
            rf"(?i)^(\s*-\s+(?:Latest source release|Target source release|Target prerelease)[^:\n]*:\s*)"
            rf"\[`(?P<tag>{RELEASE_TAG_PATTERN})`\]"
            r"\(https://github\.com/(?:Brotarbeiter|JianbinLiu-CFLab)/ros2-for-unity/releases/tag/(?P=tag)\)"
        )
        wait_clause_re = re.compile(rf"(?i)(\b(?:until|once)\s+)`{RELEASE_TAG_PATTERN}`")
        planned_bullet_re = re.compile(rf"(?i)^(\s*-\s+Planned\s+)`{RELEASE_TAG_PATTERN}`(\s+artifacts:)")
        legacy_packaged_re = re.compile(
            rf"\[`{escaped_old}`\]"
            r"\(https://github\.com/(?:Brotarbeiter|JianbinLiu-CFLab)/ros2-for-unity/releases/tag/"
            rf"{escaped_old}\)"
        )
        replacement_link = (
            f"[`{self.r2fu_version}`]"
            f"(https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/{self.r2fu_version})"
        )

        release_count = 0
        updated_lines = []
        for line in body.splitlines(keepends=True):
            line, matched = target_bullet_re.subn(rf"\g<1>{replacement_link}", line, count=1)
            release_count += matched
            lowered = line.lstrip().lower()
            if lowered.startswith(("- latest packaged windows artifact:", "- latest published packaged artifacts:")):
                if wait_clause_re.search(line):
                    line = wait_clause_re.sub(rf"\g<1>`{self.r2fu_version}`", line)
                elif is_legacy_latest:
                    line = legacy_packaged_re.sub(replacement_link, line, count=1)
            elif planned_bullet_re.match(line):
                line = planned_bullet_re.sub(rf"\g<1>`{self.r2fu_version}`\g<2>", line, count=1)
            updated_lines.append(line)
        if release_count == 0:
            raise ValueError(f"Cannot update R2FU release tag link in {self.rel(path)}: {old_r2fu}")
        body = "".join(updated_lines)

        if old_r2fu_semver != old_r2fu:
            body = self.replace_exact(body, old_r2fu_semver, self.r2fu_semver, path, "R2FU semver")
        if is_legacy_latest and old_r2fu != self.r2fu_version:
            body = re.sub(
                rf"- previous: \[`{RELEASE_TAG_PATTERN}`\]"
                r"\(https://github\.com/(?:Brotarbeiter|JianbinLiu-CFLab)/ros2-for-unity/releases/tag/"
                rf"{RELEASE_TAG_PATTERN}\)",
                f"- previous: [`{old_r2fu}`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/{old_r2fu})",
                body,
                count=1,
            )

        old_ros2cs = re.search(r"v\d+\.\d+\.\d+-jazzy-preview\.\d+", body)
        if old_ros2cs:
            body = body.replace(old_ros2cs.group(0), self.ros2cs_version)

        updated_body, count = re.subn(
            r"https://github\.com/(?:Brotarbeiter|JianbinLiu-CFLab)/ros2cs\.git(\s*\nversion:\s*)[0-9a-f]{40}",
            rf"https://github.com/Brotarbeiter/ros2cs.git\g<1>{self.ros2cs_sha}",
            body,
            count=1,
        )
        if count != 1:
            raise ValueError(f"Expected one maintained ros2cs SHA block in {self.rel(path)}, found {count}")
        self.write_if_changed(path, header + updated_body, f"update R2FU README to {self.r2fu_version}")

    def update_r2fu_windows_readme(self) -> None:
        """Update the R2FU Windows target release reference without touching history or stable links."""
        path = self.r2fu_root / "README-WINDOWS.md"
        self.require_file(path)
        text = self.read(path)
        header, body = self.split_leading_header(text)
        target_link_re = re.compile(
            rf"(?i)(target\s+(?:prerelease|release)[^:\n]*:\s*)"
            rf"\[`(?P<tag>{RELEASE_TAG_PATTERN})`\]"
            r"\(https://github\.com/(?:Brotarbeiter|JianbinLiu-CFLab)/ros2-for-unity/releases/tag/(?P=tag)\)"
        )
        updated_body, count = target_link_re.subn(
            rf"\g<1>[`{self.r2fu_version}`]"
            f"(https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/{self.r2fu_version})",
            body,
            count=1,
        )
        if count == 0:
            if re.search(r"(?i)latest published windows release|target\s+(?:prerelease|release)", body):
                raise ValueError(f"Cannot match target release link in {self.rel(path)}")
            old_r2fu = re.search(RELEASE_TAG_PATTERN, body)
            if not old_r2fu:
                raise ValueError(f"Cannot detect current R2FU Windows release tag in {self.rel(path)}")
            old_r2fu_semver = re.match(r"^(v\d+\.\d+\.\d+)", old_r2fu.group(0)).group(1)
            updated_body = body.replace(old_r2fu.group(0), self.r2fu_version)
            if old_r2fu_semver != old_r2fu.group(0):
                updated_body = updated_body.replace(old_r2fu_semver, self.r2fu_semver)
            updated_body = re.sub(r"v\d+\.\d+\.\d+-jazzy-preview\.\d+", self.ros2cs_version, updated_body)
        self.write_if_changed(path, header + updated_body, f"update R2FU Windows snapshot to {self.r2fu_version}")

    def run(self) -> int:
        """Apply or report all release-reference edits."""
        self.update_ros2cs_readme()
        self.update_ros2cs_windows_readme()
        self.update_r2fu_repos_pin()
        self.update_r2fu_readme()
        self.update_r2fu_windows_readme()
        # Every target is checked and planned above, so a rejected file leaves all of them unchanged.
        if not self.dry_run:
            self.write_pending()

        prefix = "[DRY-RUN]" if self.dry_run else "[bump_ros2unity_versions]"
        if not self.changes:
            print(f"{prefix} version references are already synchronized.")
            return EXIT_SUCCESS

        print(f"{prefix} planned changes:" if self.dry_run else f"{prefix} updated files:")
        for change in self.changes:
            print(f"  - {self.rel(change.path)}: {change.action}")
        return EXIT_SUCCESS


def git_head(repo: Path) -> str:
    """Return the current HEAD SHA for a repository."""
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return result.stdout.strip()


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments for the workspace version sync."""
    parser = argparse.ArgumentParser(description="Synchronize ros2cs and ros2-for-unity release references.")
    parser.add_argument("--ros2cs-version", required=True, help="ros2cs release tag, for example v0.7.0")
    parser.add_argument("--r2fu-version", required=True, help="R2FU release tag, for example v0.7.0")
    parser.add_argument("--ros2cs-sha", help="ros2cs commit SHA to pin; defaults to ros2cs HEAD")
    parser.add_argument("--workspace-root", type=Path, help="Workspace root containing ros2cs and ros2-for-unity.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned changes without writing files.")
    return parser.parse_args()


def main() -> int:
    """Validate CLI input and run the version sync."""
    args = parse_args()
    if not RELEASE_TAG_RE.match(args.ros2cs_version):
        raise SystemExit(f"Invalid --ros2cs-version: {args.ros2cs_version}")
    if not RELEASE_TAG_RE.match(args.r2fu_version):
        raise SystemExit(f"Invalid --r2fu-version: {args.r2fu_version}")

    workspace_root = args.workspace_root or Path(__file__).resolve().parents[WORKSPACE_ROOT_PARENT_DEPTH]
    workspace_root = workspace_root.resolve()
    ros2cs_root = workspace_root / "third-party" / "ros2cs"
    if not ros2cs_root.exists():
        ros2cs_root = workspace_root / "ros2cs"
    ros2cs_sha = args.ros2cs_sha or git_head(ros2cs_root)
    if not SHA_RE.match(ros2cs_sha):
        raise SystemExit(f"Invalid ros2cs SHA: {ros2cs_sha}")

    return VersionSync(
        workspace_root=workspace_root,
        ros2cs_version=args.ros2cs_version,
        r2fu_version=args.r2fu_version,
        ros2cs_sha=ros2cs_sha,
        dry_run=args.dry_run,
    ).run()


if __name__ == "__main__":
    raise SystemExit(main())
