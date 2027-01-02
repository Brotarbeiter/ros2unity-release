#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0
#
# Tests for target-prerelease and target-source-release README format handling.

"""Format-preservation regression tests for bump_ros2unity_versions.py."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[2] / "release" / "bump_ros2unity_versions.py"
MODULE_SPEC = importlib.util.spec_from_file_location("bump_ros2unity_versions_formats_target", SCRIPT_PATH)
if MODULE_SPEC is None or MODULE_SPEC.loader is None:
    raise RuntimeError(f"Cannot load {SCRIPT_PATH}")
MODULE = importlib.util.module_from_spec(MODULE_SPEC)
sys.modules[MODULE_SPEC.name] = MODULE
MODULE_SPEC.loader.exec_module(MODULE)


class VersionSyncPrereleaseFormatTests(unittest.TestCase):
    """Verify current target-prerelease and target-source-release README formats preserve history."""

    old_sha = "a" * 40
    new_sha = "b" * 40

    def create_prerelease_workspace(self, root: Path, *, ros2cs_tag: str = "v1.3.0-rc.1") -> None:
        ros2cs = root / "ros2cs"
        r2fu = root / "ros2-for-unity"
        ros2cs.mkdir(parents=True)
        r2fu.mkdir(parents=True)

        (ros2cs / "README.md").write_text(
            "Ros2cs\n=============\n\n"
            "> Modifications by Jianbin Liu:\n"
            "> - Refreshed the verification evidence baseline to v1.1.0.\n"
            "> - Updated release references to v1.2.0.\n"
            "> - Updated target prerelease references to v1.3.0-rc.1.\n\n"
            "Downstream projects (latest stable: `v1.2.0`; target prerelease, pending verification: "
            f"`{ros2cs_tag}`):\n\n"
            "```text\n"
            "https://github.com/Brotarbeiter/ros2cs.git\n"
            f"version: {ros2cs_tag}\n"
            "```\n\n"
            f"- target prerelease (pending verification): https://github.com/Brotarbeiter/ros2cs/releases/tag/{ros2cs_tag}\n"
            "- latest stable: https://github.com/Brotarbeiter/ros2cs/releases/tag/v1.2.0\n\n"
            "Evidence baseline: v1.1.0 and v1.2.0 fixes.\n",
            encoding="utf-8",
        )
        (ros2cs / "README-WINDOWS.md").write_text(
            "# ROS2CS - Windows\n\n"
            "> Modifications by Jianbin Liu:\n"
            "> - Updated the target release tag to v1.2.0.\n"
            "> - Updated the target prerelease tag to v1.3.0-rc.1.\n\n"
            f"- Target prerelease (pending release verification): [`{ros2cs_tag}`]"
            f"(https://github.com/Brotarbeiter/ros2cs/releases/tag/{ros2cs_tag}) "
            "(latest stable: [`v1.2.0`](https://github.com/Brotarbeiter/ros2cs/releases/tag/v1.2.0)).\n\n"
            "Historical v1.1.0 DLL mismatch note.\n",
            encoding="utf-8",
        )
        (r2fu / "ros2cs.repos").write_text(
            "# - Updated the pin to ros2cs v1.3.0-rc.1.\n"
            "repositories:\n"
            "  src/ros2cs/:\n"
            "    type: git\n"
            "    url: https://github.com/Brotarbeiter/ros2cs.git\n"
            f"    version: {self.old_sha}\n",
            encoding="utf-8",
        )
        (r2fu / "README.md").write_text(
            "<!--\n"
            "Modifications by Jianbin Liu:\n"
            "- Updated release references to v1.2.0.\n"
            "- Updated target prerelease references and ros2cs pin to v1.3.0-rc.1.\n"
            "-->\n\n"
            "```text\n"
            "https://github.com/Brotarbeiter/ros2cs.git\n"
            f"version: {self.old_sha}\n"
            "```\n\n"
            "- Target prerelease: [`v1.3.0-rc.1`]"
            "(https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0-rc.1) "
            "(latest stable: [`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0)).\n"
            "- Latest packaged Windows artifact: [`v1.2.0`]"
            "(https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0) "
            "until `v1.3.0-rc.1` prerelease validation completes.\n"
            "- Planned `v1.3.0-rc.1` artifacts: Windows and WSL2 ZIPs.\n"
            "- Windows packaging fix for `v1.2.0`: fixed `v1.1.0` mismatch.\n\n"
            "## Releases\n\n"
            "- target prerelease: [`v1.3.0-rc.1`]"
            "(https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0-rc.1)\n"
            "- latest published packaged artifacts: [`v1.2.0`]"
            "(https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0) "
            "(replaced once `v1.3.0-rc.1` is verified and published)\n"
            "- Windows typesupport kits (starting with `v1.2.0`): kit ZIPs\n"
            "- previous: [`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0)\n",
            encoding="utf-8",
        )
        (r2fu / "README-WINDOWS.md").write_text(
            "<!--\n"
            "Modifications by Jianbin Liu:\n"
            "- Updated target release to v1.2.0.\n"
            "- Updated target prerelease to v1.3.0-rc.1.\n"
            "-->\n\n"
            "# ROS2 For Unity - Windows\n\n"
            "Latest published Windows release:\n"
            "[`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0); target prerelease:\n"
            "[`v1.3.0-rc.1`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0-rc.1).\n",
            encoding="utf-8",
        )

    def test_prerelease_bump_preserves_history_and_stable_references(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.create_prerelease_workspace(root, ros2cs_tag="v1.3.0-rc.1")
            sync = MODULE.VersionSync(
                workspace_root=root,
                ros2cs_version="v1.3.0-rc.2",
                r2fu_version="v1.3.0-rc.2",
                ros2cs_sha=self.new_sha,
                dry_run=False,
            )

            self.assertEqual(MODULE.EXIT_SUCCESS, sync.run())
            self.assertEqual(5, len(sync.changes))

            r2cs_readme = (root / "ros2cs" / "README.md").read_text(encoding="utf-8")
            self.assertIn("> - Updated target prerelease references to v1.3.0-rc.1.", r2cs_readme)
            self.assertIn("version: v1.3.0-rc.2", r2cs_readme)
            self.assertIn("pending verification: `v1.3.0-rc.2`", r2cs_readme)
            self.assertIn("ros2cs/releases/tag/v1.3.0-rc.2", r2cs_readme)
            self.assertIn("- latest stable: https://github.com/Brotarbeiter/ros2cs/releases/tag/v1.2.0", r2cs_readme)
            self.assertIn("Evidence baseline: v1.1.0 and v1.2.0 fixes.", r2cs_readme)

            r2cs_win = (root / "ros2cs" / "README-WINDOWS.md").read_text(encoding="utf-8")
            self.assertIn("> - Updated the target release tag to v1.2.0.", r2cs_win)
            self.assertIn("> - Updated the target prerelease tag to v1.3.0-rc.1.", r2cs_win)
            self.assertIn("[`v1.3.0-rc.2`](https://github.com/Brotarbeiter/ros2cs/releases/tag/v1.3.0-rc.2)", r2cs_win)
            self.assertIn("latest stable: [`v1.2.0`](https://github.com/Brotarbeiter/ros2cs/releases/tag/v1.2.0)", r2cs_win)
            self.assertIn("Historical v1.1.0 DLL mismatch note.", r2cs_win)

            r2fu_readme = (root / "ros2-for-unity" / "README.md").read_text(encoding="utf-8")
            self.assertIn("- Updated target prerelease references and ros2cs pin to v1.3.0-rc.1.", r2fu_readme)
            self.assertIn("Target prerelease: [`v1.3.0-rc.2`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0-rc.2)", r2fu_readme)
            self.assertIn("latest stable: [`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0)", r2fu_readme)
            self.assertIn("until `v1.3.0-rc.2` prerelease validation completes.", r2fu_readme)
            self.assertIn("- Planned `v1.3.0-rc.2` artifacts:", r2fu_readme)
            self.assertIn("- Windows packaging fix for `v1.2.0`: fixed `v1.1.0` mismatch.", r2fu_readme)
            self.assertIn("- target prerelease: [`v1.3.0-rc.2`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0-rc.2)", r2fu_readme)
            self.assertIn(
                "- latest published packaged artifacts: [`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0) "
                "(replaced once `v1.3.0-rc.2` is verified and published)",
                r2fu_readme,
            )
            self.assertIn("- Windows typesupport kits (starting with `v1.2.0`): kit ZIPs", r2fu_readme)
            self.assertIn("- previous: [`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0)", r2fu_readme)
            self.assertIn("version: " + self.new_sha, r2fu_readme)

            r2fu_win = (root / "ros2-for-unity" / "README-WINDOWS.md").read_text(encoding="utf-8")
            self.assertIn("- Updated target release to v1.2.0.", r2fu_win)
            self.assertIn("- Updated target prerelease to v1.3.0-rc.1.", r2fu_win)
            self.assertIn("Latest published Windows release:\n[`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0)", r2fu_win)
            self.assertIn("target prerelease:\n[`v1.3.0-rc.2`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0-rc.2)", r2fu_win)

    def test_already_bumped_ros2cs_leaves_ros2cs_unchanged_and_updates_r2fu_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.create_prerelease_workspace(root, ros2cs_tag="v1.3.0-rc.2")
            sync = MODULE.VersionSync(
                workspace_root=root,
                ros2cs_version="v1.3.0-rc.2",
                r2fu_version="v1.3.0-rc.2",
                ros2cs_sha=self.new_sha,
                dry_run=False,
            )

            self.assertEqual(MODULE.EXIT_SUCCESS, sync.run())
            changed = [sync.rel(change.path) for change in sync.changes]
            self.assertEqual(
                ["ros2-for-unity/ros2cs.repos", "ros2-for-unity/README.md", "ros2-for-unity/README-WINDOWS.md"],
                changed,
            )

    def test_target_source_release_format_advances_without_rewriting_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.create_prerelease_workspace(root, ros2cs_tag="v1.2.0")
            r2fu_readme = root / "ros2-for-unity" / "README.md"
            r2fu_readme.write_text(
                "<!--\n- Updated release references to v1.2.0.\n-->\n"
                "https://github.com/Brotarbeiter/ros2cs.git\n"
                f"version: {self.old_sha}\n\n"
                "- Target source release: [`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0) "
                "(previous: [`v1.1.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.1.0)).\n"
                "- Latest packaged Windows artifact: [`v1.1.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.1.0) "
                "until `v1.2.0` release verification completes.\n"
                "- Planned `v1.2.0` artifacts: ZIPs.\n"
                "- Windows packaging fix for `v1.2.0`: details.\n\n"
                "## Releases\n\n"
                "- target source release: [`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0)\n"
                "- latest published packaged artifacts: [`v1.1.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.1.0) "
                "(replaced once `v1.2.0` is verified and published)\n"
                "- Windows typesupport kits (starting with `v1.2.0`): kit ZIPs\n"
                "- previous: [`v1.1.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.1.0)\n",
                encoding="utf-8",
            )
            sync = MODULE.VersionSync(
                workspace_root=root,
                ros2cs_version="v1.3.0",
                r2fu_version="v1.3.0",
                ros2cs_sha=self.new_sha,
                dry_run=False,
            )

            self.assertEqual(MODULE.EXIT_SUCCESS, sync.run())
            updated = r2fu_readme.read_text(encoding="utf-8")
            self.assertIn("- Updated release references to v1.2.0.", updated)
            self.assertIn("Target source release: [`v1.3.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0)", updated)
            self.assertIn("(previous: [`v1.1.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.1.0))", updated)
            self.assertIn("until `v1.3.0` release verification completes.", updated)
            self.assertIn("- Planned `v1.3.0` artifacts: ZIPs.", updated)
            self.assertIn("- Windows packaging fix for `v1.2.0`: details.", updated)
            self.assertIn("- target source release: [`v1.3.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.3.0)", updated)
            self.assertIn(
                "- latest published packaged artifacts: [`v1.1.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.1.0) "
                "(replaced once `v1.3.0` is verified and published)",
                updated,
            )
            self.assertIn("- Windows typesupport kits (starting with `v1.2.0`): kit ZIPs", updated)
            self.assertIn("- previous: [`v1.1.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.1.0)", updated)

    def test_malformed_modern_r2fu_windows_readme_fails_without_clobbering_stable_release(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.create_prerelease_workspace(root, ros2cs_tag="v1.3.0-rc.2")
            win_readme = root / "ros2-for-unity" / "README-WINDOWS.md"
            original = (
                "Latest published Windows release:\n"
                "[`v1.2.0`](https://github.com/Brotarbeiter/ros2-for-unity/releases/tag/v1.2.0); "
                "target prerelease: missing-link.\n"
            )
            win_readme.write_text(original, encoding="utf-8")
            sync = MODULE.VersionSync(
                workspace_root=root,
                ros2cs_version="v1.3.0-rc.2",
                r2fu_version="v1.3.0-rc.2",
                ros2cs_sha=self.new_sha,
                dry_run=False,
            )

            with self.assertRaisesRegex(ValueError, "Cannot match target release link"):
                sync.run()
            self.assertEqual(original, win_readme.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
