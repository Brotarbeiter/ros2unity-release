#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for matrix definition binding, host caching, baseline hashes, and player log archiving."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

VALIDATE_DIR = pathlib.Path(__file__).resolve().parents[2] / "validate"
if str(VALIDATE_DIR) not in sys.path:
    sys.path.insert(0, str(VALIDATE_DIR))

import _verification_ledger as vl  # noqa: E402
import _verification_non_unity as vnu  # noqa: E402
import _verification_unity as vu  # noqa: E402


def _mini_matrix() -> list[dict[str, object]]:
    return [
        {
            "id": "item-a", "kind": "archive_metadata", "platform": "windows_x86_64",
            "distro": "jazzy", "rmw": None, "backend": None, "unityVersion": None,
            "zipRelativePath": "jazzy/a.zip",
        },
        {
            "id": "item-b", "kind": "player_smoke", "platform": "windows_x86_64",
            "distro": "jazzy", "rmw": "rmw_cyclonedds_cpp", "backend": "mono",
            "unityVersion": "6000.0.74f1", "zipRelativePath": "jazzy/a.zip",
        },
    ]


class ReleaseVerificationGuardTests(unittest.TestCase):
    def test_matrix_definition_binding_rejects_modified_item_in_verify_and_resume(self) -> None:
        matrix = _mini_matrix()
        digests = {"jazzy/a.zip": "1" * 64}
        tampered = [{**matrix[0], "kind": "archive_metadata"}, {**matrix[1], "kind": "archive_metadata", "backend": "il2cpp", "runCount": 1}]
        ledger = vl.empty_ledger("v1.3.0-rc.1", vl.DEFAULT_MATRIX_PATH)
        vl.record_attempt(ledger, "item-a", {
            "status": "PASS", "zipSha256": "1" * 64,
            "itemDefinitionSha256": vl.item_definition_sha256(tampered[0]), "testSourceCommit": "c1",
        })
        vl.record_attempt(ledger, "item-b", {
            "status": "PASS", "zipSha256": "1" * 64,
            "itemDefinitionSha256": vl.item_definition_sha256(tampered[1]), "testSourceCommit": "c1",
        })
        problems = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertTrue(any("item-b: matrix item definition mismatch" in p for p in problems))
        self.assertFalse(vl.can_resume_item(
            ledger, "item-b", expected_zip_sha256="1" * 64,
            expected_test_source_commit="c1",
            expected_item_def_sha256=vl.item_definition_sha256(matrix[1]),
        ))
        vl.record_attempt(ledger, "item-b", {
            "status": "SKIP", "skipReason": "Not applicable", "zipSha256": "1" * 64,
            "itemDefinitionSha256": vl.item_definition_sha256(tampered[1]),
        })
        problems = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertTrue(any("item-b: matrix item definition mismatch" in p for p in problems))

    def test_unity_host_cache_invalidates_on_test_source_commit_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            template = root / "template"
            template.mkdir()
            (template / "prepare_host.ps1").write_text("# stub\n", encoding="utf-8")
            (template / "marker.txt").write_text("v1\n", encoding="utf-8")
            host_dir = root / "host"
            zip_path = root / "z.zip"
            zip_path.write_bytes(b"zip")
            calls = 0

            def fake_prepare(cmd, log_path, *, cwd, env=None):
                nonlocal calls
                calls += 1
                (cwd / "test-input.json").write_text(json.dumps({"call": calls}), encoding="utf-8")
                return 0

            with mock.patch.object(vu, "wait_for_idle_toolchain", return_value=None), \
                    mock.patch.object(vu, "run_cmd", side_effect=fake_prepare):
                t1 = vu.ensure_prepared_host(
                    host_template=template, host_dir=host_dir, zip_path=zip_path,
                    zip_sha256="a" * 64, test_source_commit="c1", log_path=root / "p1.log",
                )
                self.assertEqual((calls, t1), (1, {"call": 1}))
                # Same ZIP and test source commit reuses cached host.
                t2 = vu.ensure_prepared_host(
                    host_template=template, host_dir=host_dir, zip_path=zip_path,
                    zip_sha256="a" * 64, test_source_commit="c1", log_path=root / "p2.log",
                )
                self.assertEqual((calls, t2), (1, {"call": 1}))
                # Changed test source commit with identical ZIP must re-prepare and pick up new files.
                (template / "marker.txt").write_text("v2\n", encoding="utf-8")
                t3 = vu.ensure_prepared_host(
                    host_template=template, host_dir=host_dir, zip_path=zip_path,
                    zip_sha256="a" * 64, test_source_commit="c2", log_path=root / "p3.log",
                )
                self.assertEqual((calls, t3), (2, {"call": 2}))
                self.assertEqual((host_dir / "marker.txt").read_text(encoding="utf-8"), "v2\n")
                stamp = json.loads((host_dir / ".rv-host-stamp.json").read_text(encoding="utf-8"))
                self.assertEqual(stamp["testSourceCommit"], "c2")

    def test_inventory_diff_verifies_windows_and_linux_baseline_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            fake_scripts = root / "Scripts"
            baseline_rel = "artifacts/ros2-for-unity/v1.2.0"
            win_name = "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"
            win_base = root / baseline_rel / "jazzy" / "windows_x86_64" / win_name
            win_base.parent.mkdir(parents=True)
            with zipfile.ZipFile(win_base, "w") as zf:
                zf.writestr("Ros2ForUnity/Plugins/Windows/x86_64/foo.dll", b"base")
            good_sha = vl.sha256_file(win_base)
            cur_win = root / "cur" / win_name
            cur_win.parent.mkdir(parents=True)
            with zipfile.ZipFile(cur_win, "w") as zf:
                zf.writestr("Ros2ForUnity/Plugins/Windows/x86_64/foo.dll", b"cur")
            cfg_path = root / "baseline.json"
            cfg_path.write_text(json.dumps({
                "localDir": baseline_rel,
                "sha256": {"jazzy": good_sha},
                "expectedRemoved": {},
                "expectedAdded": {},
            }), encoding="utf-8")
            win_item = {"id": "inv-win", "distro": "jazzy", "platform": "windows_x86_64"}
            with mock.patch.object(vnu, "SCRIPTS_ROOT", fake_scripts):
                rep = vnu._run_inventory_diff(
                    win_item, artifact_root=root, zip_path=cur_win, baseline_config=cfg_path,
                    previous_linux_zip=None, previous_linux_zip_sha256=None, log_path=root / "w1.log",
                )
                self.assertEqual(rep["actualNativeDllCount"], 1)
                cfg_path.write_text(json.dumps({
                    "localDir": baseline_rel,
                    "sha256": {"jazzy": "0" * 64},
                    "expectedRemoved": {},
                    "expectedAdded": {},
                }), encoding="utf-8")
                with self.assertRaisesRegex(Exception, "SHA-256 mismatch"):
                    vnu._run_inventory_diff(
                        win_item, artifact_root=root, zip_path=cur_win, baseline_config=cfg_path,
                        previous_linux_zip=None, previous_linux_zip_sha256=None, log_path=root / "w2.log",
                    )

            prev_lin = root / "prev_linux.zip"
            cur_lin = root / "cur_linux.zip"
            for zp in (prev_lin, cur_lin):
                with zipfile.ZipFile(zp, "w") as zf:
                    zf.writestr("Ros2ForUnity/Plugins/Linux/x86_64/libfoo.so", b"so")
            lin_sha = vl.sha256_file(prev_lin)
            lin_item = {"id": "inv-lin", "distro": "jazzy", "platform": "ubuntu_wsl2_x86_64"}
            with self.assertRaisesRegex(RuntimeError, "requires --previous-linux-zip-sha256"):
                vnu._run_inventory_diff(
                    lin_item, artifact_root=root, zip_path=cur_lin, baseline_config=cfg_path,
                    previous_linux_zip=prev_lin, previous_linux_zip_sha256=None, log_path=root / "l1.log",
                )
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                vnu._run_inventory_diff(
                    lin_item, artifact_root=root, zip_path=cur_lin, baseline_config=cfg_path,
                    previous_linux_zip=prev_lin, previous_linux_zip_sha256="f" * 64, log_path=root / "l2.log",
                )
            rep_lin = vnu._run_inventory_diff(
                lin_item, artifact_root=root, zip_path=cur_lin, baseline_config=cfg_path,
                previous_linux_zip=prev_lin, previous_linux_zip_sha256=lin_sha, log_path=root / "l3.log",
            )
            self.assertEqual(rep_lin["previousLinuxZipSha256"], lin_sha)

    def test_unity_host_player_isolates_attempt_dirs_and_archives_logs_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            item = {
                "id": "host-jazzy-il2cpp", "kind": "unity_host_player",
                "distro": "jazzy", "backend": "il2cpp", "platform": "windows_x86_64", "runCount": 2,
            }
            seen_out_dirs: list[pathlib.Path] = []

            def make_runner(rc: int, marker: str):
                def _run(cmd, log_path, *, cwd, env=None):
                    out_exe = pathlib.Path(cmd[cmd.index("-Output") + 1])
                    out_dir = out_exe.parent
                    seen_out_dirs.append(out_dir)
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "build.log").write_text(f"build-{marker}", encoding="utf-8")
                    (out_dir / "summary.json").write_text(json.dumps({"marker": marker}), encoding="utf-8")
                    (out_dir / "player-1.log").write_text(f"player-{marker}", encoding="utf-8")
                    return rc
                return _run

            a1, a2 = root / "ev" / "attempt-1", root / "ev" / "attempt-2"
            with mock.patch.object(vu, "ensure_prepared_host", return_value={}), \
                    mock.patch.object(vu, "wait_for_idle_toolchain", return_value=None):
                with mock.patch.object(vu, "run_cmd", side_effect=make_runner(1, "fail1")):
                    rc1, _, meta1 = vu.run_unity_host_item(
                        item, r2fu_root=root, zip_path=root / "z.zip", zip_sha256="a" * 64,
                        test_source_commit="c1", unity_editor=root / "Unity.exe",
                        scratch_root=root / "sc", attempt_dir=a1, attempt_num=1, attempt_log=a1 / "a.log",
                    )
                with mock.patch.object(vu, "run_cmd", side_effect=make_runner(0, "pass2")):
                    rc2, _, meta2 = vu.run_unity_host_item(
                        item, r2fu_root=root, zip_path=root / "z.zip", zip_sha256="a" * 64,
                        test_source_commit="c1", unity_editor=root / "Unity.exe",
                        scratch_root=root / "sc", attempt_dir=a2, attempt_num=2, attempt_log=a2 / "a.log",
                    )
            self.assertEqual((rc1, rc2), (1, 0))
            self.assertNotEqual(seen_out_dirs[0], seen_out_dirs[1])
            self.assertTrue(seen_out_dirs[0].as_posix().endswith("p/jazzy/il2cpp/a1"))
            self.assertTrue(seen_out_dirs[1].as_posix().endswith("p/jazzy/il2cpp/a2"))
            self.assertEqual(len(meta1["archivedPlayerLogs"]), 3)
            self.assertEqual(len(meta2["archivedPlayerLogs"]), 3)
            self.assertEqual((a1 / "player-artifacts" / "player-1.log").read_text(encoding="utf-8"), "player-fail1")
            self.assertEqual((a1 / "player-artifacts" / "build.log").read_text(encoding="utf-8"), "build-fail1")
            self.assertEqual(json.loads((a1 / "player-artifacts" / "summary.json").read_text(encoding="utf-8")), {"marker": "fail1"})
            self.assertEqual((a2 / "player-artifacts" / "player-1.log").read_text(encoding="utf-8"), "player-pass2")


if __name__ == "__main__":
    unittest.main()
