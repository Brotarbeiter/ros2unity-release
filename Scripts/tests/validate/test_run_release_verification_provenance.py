#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for strict git checkout/worktree provenance verification and WSL2 rclpy dependency preflight."""

from __future__ import annotations

import ast
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

VALIDATE_DIR = pathlib.Path(__file__).resolve().parents[2] / "validate"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
if str(VALIDATE_DIR) not in sys.path:
    sys.path.insert(0, str(VALIDATE_DIR))

import _verification_provenance as vp  # noqa: E402
import run_release_verification as rv  # noqa: E402


def _init_git_repo(repo: pathlib.Path, files: dict[str, str] | None = None) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    payload = files or {"a.txt": "v1\n"}
    for rel, content in payload.items():
        path = repo / pathlib.PurePosixPath(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
    ).stdout.strip()


class ReleaseVerificationProvenanceTests(unittest.TestCase):
    def test_git_checkout_and_worktree_return_own_head(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            repo = root / "repo"
            sha1 = _init_git_repo(repo)
            self.assertEqual(vp.git_fingerprint(repo), sha1)

            wt = root / "wt"
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), sha1], check=True)
            self.assertEqual(vp.git_fingerprint(wt), sha1)

            wt2 = root / "wt2"
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", "feat", str(wt2), sha1], check=True)
            (wt2 / "b.txt").write_text("v2\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(wt2), "add", "b.txt"], check=True)
            subprocess.run(["git", "-C", str(wt2), "commit", "-q", "-m", "wt commit"], check=True)
            sha2 = subprocess.run(
                ["git", "-C", str(wt2), "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
            ).stdout.strip()
            self.assertNotEqual(sha1, sha2)
            self.assertEqual(vp.git_fingerprint(wt2), sha2)

    def test_plain_directory_inside_outer_repo_fails_with_worktree_hint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            outer = pathlib.Path(directory) / "outer"
            _init_git_repo(outer)
            nested = outer / ".build" / "archive-snap"
            (nested / "Scripts").mkdir(parents=True)
            (nested / "Scripts" / "tool.py").write_text("print('ok')\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "git worktree"):
                vp.git_fingerprint(nested)

            r2fu_nested = outer / "src" / "r2fu"
            (r2fu_nested / "tests").mkdir(parents=True)
            with self.assertRaisesRegex(RuntimeError, "git worktree"):
                vp.git_fingerprint(r2fu_nested)

    def test_detached_worktree_with_src_artifacts_and_ros2_windows_stays_clean(self) -> None:
        gitignore_text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("/src/", gitignore_text.splitlines())
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            repo = root / "repo"
            sha = _init_git_repo(repo, {
                ".gitignore": gitignore_text,
                "artifacts/README.md": "artifacts\n",
                "ros2-windows/README.md": "ros2\n",
                "third-party/README.md": "third-party\n",
            })
            wt = root / "wt-snap"
            subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(wt), sha], check=True)
            for rel in (
                "src/ros2cs/README.md",
                "src/ros2-for-unity/README.md",
                "artifacts/ros2-for-unity/v1.3.0-rc.2/test.zip",
                "ros2-windows/ros2_jazzy/setup.bat",
            ):
                p = wt / pathlib.PurePosixPath(rel)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x\n", encoding="utf-8")
            status = subprocess.run(
                ["git", "-C", str(wt), "status", "--porcelain"], capture_output=True, text=True, check=True,
            ).stdout.strip()
            self.assertEqual(status, "")
            self.assertEqual(vp.git_fingerprint(wt), sha)

    def test_wsl2_rclpy_preflight_reports_missing_and_blocks_before_run(self) -> None:
        script_txt = vp.build_wsl2_rclpy_preflight_script("jazzy")
        py_src = script_txt.split("exec python3 - <<'PY'\n", 1)[1].rsplit("\nPY\n", 1)[0]
        ast.parse(py_src)
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            items = [{
                "id": "actions-rclpy-jazzy-linux", "kind": "rclpy_action_interop",
                "platform": "ubuntu_wsl2_x86_64", "distro": "jazzy",
                "rmw": "rmw_fastrtps_cpp", "backend": "net8.0+rclpy",
                "unityVersion": None, "zipRelativePath": "jazzy/a.zip",
            }]
            fake_fail = mock.Mock(returncode=1, stdout="MISSING=example_interfaces.action:example-interfaces\n", stderr="")
            fake_sub_fail = mock.Mock()
            fake_sub_fail.run.return_value = fake_fail
            with mock.patch.object(vp, "win_to_wsl_path", return_value="/tmp/check.sh"), \
                    mock.patch.object(vp, "subprocess", fake_sub_fail):
                with self.assertRaisesRegex(RuntimeError, "ros-jazzy-example-interfaces"):
                    vp.check_wsl2_rclpy_dependencies(
                        selected_items=items, skips={}, wsl2_distro="Ubuntu", scratch_root=root,
                    )

            fake_sub_skip = mock.Mock()
            with mock.patch.object(vp, "subprocess", fake_sub_skip):
                vp.check_wsl2_rclpy_dependencies(
                    selected_items=items, skips={"actions-rclpy-jazzy-linux": "no wsl"},
                    wsl2_distro="Ubuntu", scratch_root=root,
                )
                fake_sub_skip.run.assert_not_called()

            fake_ok = mock.Mock(returncode=0, stdout="OK\n", stderr="")
            fake_sub_ok = mock.Mock()
            fake_sub_ok.run.return_value = fake_ok
            with mock.patch.object(vp, "win_to_wsl_path", return_value="/tmp/check.sh"), \
                    mock.patch.object(vp, "subprocess", fake_sub_ok):
                vp.check_wsl2_rclpy_dependencies(
                    selected_items=items, skips={}, wsl2_distro="Ubuntu", scratch_root=root,
                )

    def test_runner_aborts_before_recording_attempt_when_preflight_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            zp = root / "jazzy" / "a.zip"
            zp.parent.mkdir(parents=True)
            zp.write_bytes(b"zip")
            matrix = [{
                "id": "actions-rclpy-jazzy-linux", "kind": "rclpy_action_interop",
                "platform": "ubuntu_wsl2_x86_64", "distro": "jazzy",
                "rmw": "rmw_fastrtps_cpp", "backend": "net8.0+rclpy",
                "unityVersion": None, "zipRelativePath": "jazzy/a.zip",
            }]
            matrix_path = root / "matrix.json"
            matrix_path.write_text(json.dumps({"items": matrix}), encoding="utf-8")
            ledger_path = root / "ev" / "verification-ledger.json"
            with mock.patch.object(rv, "git_fingerprint", return_value="a" * 40), \
                    mock.patch.object(rv, "check_wsl2_rclpy_dependencies", side_effect=RuntimeError("missing ros-jazzy-example-interfaces")), \
                    mock.patch.object(rv, "_dispatch_item") as mock_dispatch:
                with self.assertRaisesRegex(RuntimeError, "ros-jazzy-example-interfaces"):
                    rv.main([
                        "--release-tag", "v1.3.0-rc.2-candidate",
                        "--artifact-root", str(root),
                        "--r2fu-root", str(root),
                        "--unity-windows-editor", str(root / "u0.exe"),
                        "--unity-host-editor", str(root / "u6.exe"),
                        "--matrix", str(matrix_path),
                        "--ledger", str(ledger_path),
                        "--scratch-root", str(root / "sc"),
                    ])
                mock_dispatch.assert_not_called()
                self.assertFalse(ledger_path.exists())

    def test_resume_skips_wsl2_preflight_when_linux_rclpy_item_already_passed(self) -> None:
        import _verification_ledger as vl
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            zp = root / "jazzy" / "a.zip"
            zp.parent.mkdir(parents=True)
            zp.write_bytes(b"zip")
            digest = vl.sha256_file(zp)
            matrix = [
                {
                    "id": "actions-rclpy-jazzy-linux", "kind": "rclpy_action_interop",
                    "platform": "ubuntu_wsl2_x86_64", "distro": "jazzy",
                    "rmw": "rmw_fastrtps_cpp", "backend": "net8.0+rclpy",
                    "unityVersion": None, "zipRelativePath": "jazzy/a.zip",
                },
                {
                    "id": "archive-metadata-jazzy-windows", "kind": "archive_metadata",
                    "platform": "windows_x86_64", "distro": "jazzy",
                    "rmw": None, "backend": None, "unityVersion": None,
                    "zipRelativePath": "jazzy/a.zip",
                },
            ]
            matrix_path = root / "matrix.json"
            matrix_path.write_text(json.dumps({"items": matrix}), encoding="utf-8")
            ledger_path = root / "ev" / "verification-ledger.json"
            commit = "a" * 40
            test_source = f"release:{commit}|r2fu:{commit}"
            ledger = vl.empty_ledger("v1.3.0-rc.2-candidate", matrix_path)
            vl.record_attempt(ledger, "actions-rclpy-jazzy-linux", {
                "status": "PASS", "exitCode": 0, "zipSha256": digest,
                "itemDefinitionSha256": vl.item_definition_sha256(matrix[0]),
                "unityVersion": None, "testSourceCommit": test_source,
            })
            vl.save_ledger(ledger_path, ledger)

            dispatched: list[str] = []

            def fake_dispatch(item, args, zip_path, zip_sha, test_commit, attempt_dir, attempt_num, attempt_log):
                dispatched.append(str(item["id"]))
                return 0, ["ok"], {"ok": True}

            base_argv = [
                "--release-tag", "v1.3.0-rc.2-candidate",
                "--artifact-root", str(root),
                "--r2fu-root", str(root),
                "--unity-windows-editor", str(root / "u0.exe"),
                "--unity-host-editor", str(root / "u6.exe"),
                "--matrix", str(matrix_path),
                "--ledger", str(ledger_path),
                "--scratch-root", str(root / "sc"),
                "--resume",
            ]
            # Matching PASS under --resume must NOT invoke WSL2 preflight and must run remaining items.
            fake_sub_skip = mock.Mock()
            with mock.patch.object(rv, "git_fingerprint", return_value=commit), \
                    mock.patch.object(vp, "win_to_wsl_path", return_value="/tmp/check.sh"), \
                    mock.patch.object(vp, "subprocess", fake_sub_skip), \
                    mock.patch.object(rv, "_dispatch_item", side_effect=fake_dispatch):
                rc = rv.main(base_argv)
            self.assertEqual(rc, 0)
            fake_sub_skip.run.assert_not_called()
            self.assertEqual(dispatched, ["archive-metadata-jazzy-windows"])

            # When commit changes (PASS no longer resumable), --resume MUST run WSL2 preflight and fail fast.
            fake_fail = mock.Mock(returncode=1, stdout="MISSING=example_interfaces.action:example-interfaces\n", stderr="")
            fake_sub_stale = mock.Mock()
            fake_sub_stale.run.return_value = fake_fail
            with mock.patch.object(rv, "git_fingerprint", return_value="b" * 40), \
                    mock.patch.object(vp, "win_to_wsl_path", return_value="/tmp/check.sh"), \
                    mock.patch.object(vp, "subprocess", fake_sub_stale), \
                    mock.patch.object(rv, "_dispatch_item") as mock_dispatch_stale:
                with self.assertRaisesRegex(RuntimeError, "ros-jazzy-example-interfaces"):
                    rv.main(base_argv)
            fake_sub_stale.run.assert_called_once()
            mock_dispatch_stale.assert_not_called()


if __name__ == "__main__":
    unittest.main()
