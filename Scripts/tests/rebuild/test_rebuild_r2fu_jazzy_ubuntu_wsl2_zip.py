#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0
#
# Purpose: Run the WSL2 packaging step on a fixture tree and check the ZIP it writes.

"""Behaviour tests for the Jazzy WSL2 packaging step."""

from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "rebuild" / "rebuild_r2fu_jazzy_ubuntu_wsl2_zip.py"
WORKSPACE_BUILD_ROOT = SCRIPT_PATH.resolve().parents[2] / ".build"
LEGAL_FILES = ("LICENSE.AL2", "NOTICE", "THIRD_PARTY_NOTICES.md")
STREAMING_ASSET_FIXTURES = {
    "StreamingAssets/Ros2ForUnity/share/ament_index/resource_index/packages/rmw_implementation": b"",
    "StreamingAssets/Ros2ForUnity/share/ament_index/resource_index/rmw_typesupport/rmw_fastrtps_cpp": b"fastrtps",
}


def load_module():
    spec = importlib.util.spec_from_file_location("rebuild_r2fu_jazzy_ubuntu_wsl2_zip", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def find_bash() -> str | None:
    # On Windows, System32\bash.exe starts WSL and would not see the Windows fixture paths.
    if os.name == "nt":
        git_bash = pathlib.Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"
        return str(git_bash) if git_bash.is_file() else None
    return shutil.which("bash")


def posix(path: pathlib.Path) -> str:
    return path.resolve().as_posix()


def git_bash_path(path: pathlib.Path) -> str:
    resolved = path.resolve()
    if os.name == "nt" and resolved.drive:
        return f"/{resolved.drive[0].lower()}{resolved.as_posix()[2:]}"
    return resolved.as_posix()


def run_git(repo: pathlib.Path, *args: str) -> str:
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="Release Test",
        GIT_AUTHOR_EMAIL="release-test@example.com",
        GIT_COMMITTER_NAME="Release Test",
        GIT_COMMITTER_EMAIL="release-test@example.com",
    )
    completed = subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return completed.stdout.strip()


@unittest.skipIf(find_bash() is None, "bash is not available")
class WslPackagingStepTest(unittest.TestCase):
    def make_tree(self, root: pathlib.Path) -> pathlib.Path:
        r2fu_work = root / "ros2-for-unity"
        asset = r2fu_work / "install" / "asset" / "Ros2ForUnity"
        (asset / "Plugins" / "Linux" / "x86_64").mkdir(parents=True)
        (asset / "Plugins" / "Linux" / "x86_64" / "librcl.so").write_bytes(b"rcl")
        (asset / "NOTICE").write_text("stale asset notice", encoding="utf-8")
        for name, content in STREAMING_ASSET_FIXTURES.items():
            marker = asset.parent / name
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_bytes(content)
        for name in LEGAL_FILES:
            (r2fu_work / name).write_text("root " + name, encoding="utf-8")
        return r2fu_work

    def run_step(self, r2fu_work: pathlib.Path, zip_path: pathlib.Path) -> subprocess.CompletedProcess:
        env = dict(os.environ, R2FU_WORK=posix(r2fu_work), ZIP_PATH=posix(zip_path),
                   PYTHON3=pathlib.Path(sys.executable).as_posix())
        return subprocess.run([find_bash(), "-c", load_module().PACKAGE_ZIP_SHELL], env=env,
                              capture_output=True, text=True)

    def test_zip_contains_root_licences_and_streaming_assets(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            root = pathlib.Path(temp_dir)
            r2fu_work = self.make_tree(root)
            zip_path = root / "out.zip"

            completed = self.run_step(r2fu_work, zip_path)

            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            with zipfile.ZipFile(zip_path) as archive:
                names = [name for name in archive.namelist() if not name.endswith("/")]
                for name in LEGAL_FILES:
                    self.assertEqual(names.count(f"Ros2ForUnity/{name}"), 1, name)
                    self.assertEqual(archive.read(f"Ros2ForUnity/{name}"), ("root " + name).encode())
                self.assertIn("Ros2ForUnity/Plugins/Linux/x86_64/librcl.so", names)
                for name, content in STREAMING_ASSET_FIXTURES.items():
                    self.assertIn(name, names)
                    self.assertEqual(archive.read(name), content)

    def test_missing_streaming_assets_index_stops_before_zipping(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            root = pathlib.Path(temp_dir)
            r2fu_work = self.make_tree(root)
            asset = r2fu_work / "install" / "asset"
            for name in STREAMING_ASSET_FIXTURES:
                (asset / name).unlink()
            zip_path = root / "out.zip"

            completed = self.run_step(r2fu_work, zip_path)

            self.assertEqual(completed.returncode, 3, completed.stdout + completed.stderr)
            self.assertIn("StreamingAssets resource index", completed.stderr)
            self.assertFalse(zip_path.exists())

    def test_missing_third_party_notices_stops_before_zipping(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            root = pathlib.Path(temp_dir)
            r2fu_work = self.make_tree(root)
            (r2fu_work / "THIRD_PARTY_NOTICES.md").unlink()
            zip_path = root / "out.zip"

            completed = self.run_step(r2fu_work, zip_path)

            self.assertEqual(completed.returncode, 3, completed.stdout + completed.stderr)
            self.assertFalse(zip_path.exists())

    def test_build_wsl_script_includes_trap_cleanup_and_merge_install_tests(self):
        script = load_module().build_wsl_script(
            workspace_name="r2fu-test-jazzy",
            r2fu_source_wsl="/mnt/d/r2fu",
            ros2cs_source_wsl="/mnt/d/ros2cs",
            r2fu_commit="a" * 40,
            ros2cs_commit="b" * 40,
            output_dir_wsl="/mnt/d/out",
            logs_dir_wsl="/mnt/d/logs",
            artifact_basename="Ros2ForUnity_jazzy_standalone_ubuntu_wsl2_x86_64",
            parallel_workers=4,
            clean_workspace=True,
            skip_tests=False,
            keep_workspace=False,
        )
        self.assertIn("trap cleanup_workspace EXIT", script)
        self.assertIn('cd "$R2FU_WORK/src/ros2cs"', script)
        self.assertIn("colcon test --merge-install", script)
        self.assertIn('export DOTNET_ROOT="${DOTNET_ROOT:-$HOME/.dotnet}"', script)
        self.assertIn('CLOSURE_CHECK="$R2FU_WORK/docker/check_native_closure.sh"', script)
        self.assertIn('"$HOME"/r2fu-*) rm -rf "$WORK_ROOT" ;;', script)
        self.assertNotIn("libssl.so", script)

    def test_cleanup_trap_runs_on_failure_and_honors_keep_workspace(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            home = pathlib.Path(temp_dir) / "home"
            home.mkdir()
            module = load_module()
            script = module.build_wsl_script(
                workspace_name="r2fu-trap-check",
                r2fu_source_wsl="/unused",
                ros2cs_source_wsl="/unused",
                r2fu_commit="a" * 40,
                ros2cs_commit="b" * 40,
                output_dir_wsl="/unused",
                logs_dir_wsl="/unused",
                artifact_basename="artifact",
                parallel_workers=1,
                clean_workspace=True,
                skip_tests=False,
                keep_workspace=False,
            )
            start = script.index("cleanup_workspace() {")
            fn_end = script.index('\nmkdir -p "$OUTPUT_DIR"')
            cleanup_fn = script[start:fn_end]

            work_root = home / "r2fu-trap-check"
            work_root.mkdir()
            (work_root / "stale.txt").write_text("stale", encoding="utf-8")
            fail_run = subprocess.run(
                [
                    find_bash(), "-c",
                    f'set -euo pipefail\nWORK_ROOT="$HOME/r2fu-trap-check"\n{cleanup_fn}\ntrap cleanup_workspace EXIT\nexit 17\n',
                ],
                env=dict(os.environ, HOME=posix(home), KEEP_WORKSPACE="0"),
                capture_output=True,
                text=True,
            )
            self.assertEqual(fail_run.returncode, 17, fail_run.stdout + fail_run.stderr)
            self.assertFalse(work_root.exists())

            work_root.mkdir()
            keep_run = subprocess.run(
                [
                    find_bash(), "-c",
                    f'set -euo pipefail\nWORK_ROOT="$HOME/r2fu-trap-check"\n{cleanup_fn}\ntrap cleanup_workspace EXIT\nexit 19\n',
                ],
                env=dict(os.environ, HOME=posix(home), KEEP_WORKSPACE="1"),
                capture_output=True,
                text=True,
            )
            self.assertEqual(keep_run.returncode, 19, keep_run.stdout + keep_run.stderr)
            self.assertTrue(work_root.exists())

            unsafe_root = home / "not-r2fu-dir"
            unsafe_root.mkdir()
            unsafe_run = subprocess.run(
                [
                    find_bash(), "-c",
                    f'set -euo pipefail\nWORK_ROOT="$HOME/not-r2fu-dir"\n{cleanup_fn}\ntrap cleanup_workspace EXIT\nexit 0\n',
                ],
                env=dict(os.environ, HOME=posix(home), KEEP_WORKSPACE="0"),
                capture_output=True,
                text=True,
            )
            self.assertEqual(unsafe_run.returncode, 2, unsafe_run.stdout + unsafe_run.stderr)
            self.assertTrue(unsafe_root.exists())

    def test_failed_wsl_build_preserves_existing_outputs(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        module = load_module()
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            root = pathlib.Path(temp_dir)
            r2fu = root / "r2fu"
            ros2cs = root / "ros2cs"
            out = root / "out"
            logs = root / "logs"
            tmp = root / "tmp"
            for directory in (r2fu, ros2cs, out, logs, tmp):
                directory.mkdir()
            base = module.DEFAULT_ARTIFACT_BASENAME
            previous = {
                out / f"{base}.zip": b"old zip",
                out / f"{base}.sha256.txt": b"old sha",
                out / f"{base}.manifest.json": b"old manifest",
            }
            for path, content in previous.items():
                path.write_bytes(content)

            def fake_wsl_path(path: pathlib.Path, *, distro: str | None) -> str:
                return posix(path)

            with (
                mock.patch.object(module, "git_info", return_value={"commit": "a" * 40, "shortCommit": "aaaaaaa", "branch": "main"}),
                mock.patch.object(module, "wsl_path", side_effect=fake_wsl_path),
                mock.patch.object(module, "run_streamed", side_effect=subprocess.CalledProcessError(1, ["wsl.exe"])),
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    module.main([
                        "--r2fu-root", str(r2fu),
                        "--ros2cs-root", str(ros2cs),
                        "--output-dir", str(out),
                        "--logs-dir", str(logs),
                        "--temp-dir", str(tmp),
                    ])

            self.assertEqual(set(out.iterdir()), set(previous))
            for path, content in previous.items():
                self.assertEqual(path.read_bytes(), content)

    def test_build_wsl_script_forwards_release_tag_without_force_fetch(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        module = load_module()
        script = module.build_wsl_script(
            workspace_name="r2fu-test-jazzy",
            r2fu_source_wsl="/mnt/d/r2fu",
            ros2cs_source_wsl="/mnt/d/ros2cs",
            r2fu_commit="a" * 40,
            ros2cs_commit="b" * 40,
            output_dir_wsl="/mnt/d/out",
            logs_dir_wsl="/mnt/d/logs",
            artifact_basename="artifact",
            parallel_workers=4,
            clean_workspace=True,
            skip_tests=False,
            keep_workspace=False,
            release_tag="v1.3.0-rc.2",
        )
        self.assertIn("RELEASE_TAG=v1.3.0-rc.2", script)
        self.assertIn('"refs/tags/$RELEASE_TAG:refs/tags/$RELEASE_TAG"', script)
        self.assertNotIn("+refs/tags/", script)

        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            root = pathlib.Path(temp_dir)
            r2fu, ros2cs, out, logs, tmp = (root / name for name in ("r2fu", "ros2cs", "out", "logs", "tmp"))
            for directory in (r2fu, ros2cs, out, logs, tmp):
                directory.mkdir()
            with (
                mock.patch.object(
                    module,
                    "validate_release_source_identity",
                    return_value={"releaseTag": "v1.3.0-rc.2", "ros2csSha": "b" * 40, "ros2ForUnitySha": "a" * 40, "ros2csReposPin": "b" * 40},
                ),
                mock.patch.object(module, "git_info", side_effect=[
                    {"commit": "a" * 40, "shortCommit": "aaaaaaa", "branch": ""},
                    {"commit": "b" * 40, "shortCommit": "bbbbbbb", "branch": ""},
                ]),
                mock.patch.object(module, "wsl_path", side_effect=lambda p, *, distro: posix(p)),
            ):
                rc = module.main([
                    "--dry-run",
                    "--release-tag", "v1.3.0-rc.2",
                    "--r2fu-root", str(r2fu),
                    "--ros2cs-root", str(ros2cs),
                    "--output-dir", str(out),
                    "--logs-dir", str(logs),
                    "--temp-dir", str(tmp),
                ])
            self.assertEqual(rc, 0)
            written = (tmp / f"{module.DEFAULT_ARTIFACT_BASENAME}.sh").read_text(encoding="utf-8")
            self.assertIn("RELEASE_TAG=v1.3.0-rc.2", written)

    def make_unpushed_tag_repos(self, root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, str, str]:
        origin = root / "origin.git"
        local_ros2cs = root / "local_ros2cs"
        work_root = root / "r2fu_work"
        work_ros2cs = work_root / "src" / "ros2cs"
        origin.mkdir()
        run_git(origin, "init", "--bare", "-b", "main")
        seed = root / "seed"
        seed.mkdir()
        run_git(seed, "init", "-b", "main")
        (seed / "f.txt").write_text("v1\n", encoding="utf-8")
        run_git(seed, "add", "f.txt")
        run_git(seed, "commit", "-m", "c1")
        run_git(seed, "tag", "-a", "v1.0.0", "-m", "v1.0.0")
        c1 = run_git(seed, "rev-parse", "HEAD")
        (seed / "f.txt").write_text("v2\n", encoding="utf-8")
        run_git(seed, "commit", "-am", "c2")
        c2 = run_git(seed, "rev-parse", "HEAD")
        run_git(seed, "remote", "add", "origin", str(origin))
        run_git(seed, "push", "origin", "HEAD:refs/heads/main", "refs/tags/v1.0.0")

        subprocess.run(["git", "clone", str(origin), str(local_ros2cs)], check=True, capture_output=True)
        run_git(local_ros2cs, "tag", "-a", "v1.1.0", "-m", "local unpushed v1.1.0")
        work_ros2cs.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", str(origin), str(work_ros2cs)], check=True, capture_output=True)
        return origin, local_ros2cs, work_root, c1, c2

    def run_sync_ros2cs(
        self, work_root: pathlib.Path, local_ros2cs: pathlib.Path, ros2cs_commit: str, release_tag: str
    ) -> subprocess.CompletedProcess:
        env = dict(
            os.environ,
            ROS2CS_SOURCE=git_bash_path(local_ros2cs),
            ROS2CS_COMMIT=ros2cs_commit,
            RELEASE_TAG=release_tag,
        )
        return subprocess.run(
            [find_bash(), "-c", f"set -euo pipefail\n{load_module().SYNC_ROS2CS_SHELL}"],
            cwd=work_root,
            env=env,
            capture_output=True,
            text=True,
        )

    def test_sync_ros2cs_fetches_unpushed_local_release_tag(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            origin, local_ros2cs, work_root, _c1, c2 = self.make_unpushed_tag_repos(pathlib.Path(temp_dir))
            work_ros2cs = work_root / "src" / "ros2cs"
            self.assertNotEqual(run_git(work_ros2cs, "describe", "--tags", "--always"), "v1.1.0")

            completed = self.run_sync_ros2cs(work_root, local_ros2cs, c2, "v1.1.0")

            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertEqual(run_git(work_ros2cs, "describe", "--tags", "--always"), "v1.1.0")
            self.assertEqual(
                run_git(work_ros2cs, "rev-parse", "refs/tags/v1.1.0"),
                run_git(local_ros2cs, "rev-parse", "refs/tags/v1.1.0"),
            )
            self.assertEqual(run_git(origin, "tag", "-l", "v1.1.0"), "")

            # Re-running when the identical tag already exists must remain a clean no-op.
            repeat = self.run_sync_ros2cs(work_root, local_ros2cs, c2, "v1.1.0")
            self.assertEqual(repeat.returncode, 0, repeat.stdout + repeat.stderr)

    def test_sync_ros2cs_rejects_conflicting_tag_and_mismatched_commit(self):
        WORKSPACE_BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            _origin, local_ros2cs, work_root, c1, c2 = self.make_unpushed_tag_repos(pathlib.Path(temp_dir))
            work_ros2cs = work_root / "src" / "ros2cs"
            run_git(work_ros2cs, "tag", "-a", "v1.1.0", c1, "-m", "conflicting tag")
            existing_oid = run_git(work_ros2cs, "rev-parse", "refs/tags/v1.1.0")

            conflict = self.run_sync_ros2cs(work_root, local_ros2cs, c2, "v1.1.0")

            self.assertNotEqual(conflict.returncode, 0)
            self.assertEqual(run_git(work_ros2cs, "rev-parse", "refs/tags/v1.1.0"), existing_oid)

        with tempfile.TemporaryDirectory(dir=WORKSPACE_BUILD_ROOT) as temp_dir:
            _origin, local_ros2cs, work_root, c1, _c2 = self.make_unpushed_tag_repos(pathlib.Path(temp_dir))
            mismatch = self.run_sync_ros2cs(work_root, local_ros2cs, c1, "v1.1.0")
            self.assertEqual(mismatch.returncode, 3, mismatch.stdout + mismatch.stderr)
            self.assertIn("resolves to", mismatch.stderr)


if __name__ == "__main__":
    unittest.main()
