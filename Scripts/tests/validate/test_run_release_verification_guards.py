#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for matrix definition binding, host caching, baseline hashes, and player log archiving."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

VALIDATE_DIR = pathlib.Path(__file__).resolve().parents[2] / "validate"
if str(VALIDATE_DIR) not in sys.path:
    sys.path.insert(0, str(VALIDATE_DIR))

import _verification_env as ve  # noqa: E402
import _verification_features as vf  # noqa: E402
import _verification_ledger as vl  # noqa: E402
import _verification_non_unity as vnu  # noqa: E402
import _verification_unity as vu  # noqa: E402
import run_release_verification as rv  # noqa: E402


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

            def fake_prepare(cmd, log_path, *, cwd, env=None, unset_env=(), timeout_seconds=None):
                nonlocal calls
                calls += 1
                (cwd / "test-input.json").write_text(json.dumps({"call": calls, "zipSha256": "a" * 64}), encoding="utf-8")
                return 0

            with mock.patch.object(vu, "wait_for_idle_toolchain", return_value=None), \
                    mock.patch.object(vu, "run_cmd", side_effect=fake_prepare):
                t1 = vu.ensure_prepared_host(
                    host_template=template, host_dir=host_dir, zip_path=zip_path,
                    zip_sha256="a" * 64, test_source_commit="c1", log_path=root / "p1.log",
                )
                self.assertEqual((calls, t1["call"]), (1, 1))
                # Same ZIP and test source commit reuses cached host.
                t2 = vu.ensure_prepared_host(
                    host_template=template, host_dir=host_dir, zip_path=zip_path,
                    zip_sha256="a" * 64, test_source_commit="c1", log_path=root / "p2.log",
                )
                self.assertEqual((calls, t2["call"]), (1, 1))
                # Changed test source commit with identical ZIP must re-prepare and pick up new files.
                (template / "marker.txt").write_text("v2\n", encoding="utf-8")
                t3 = vu.ensure_prepared_host(
                    host_template=template, host_dir=host_dir, zip_path=zip_path,
                    zip_sha256="a" * 64, test_source_commit="c2", log_path=root / "p3.log",
                )
                self.assertEqual((calls, t3["call"]), (2, 2))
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
                def _run(cmd, log_path, *, cwd, env=None, unset_env=(), timeout_seconds=None):
                    self.assertEqual(env, {"RMW_IMPLEMENTATION": "rmw_fastrtps_cpp"})
                    self.assertIn("CYCLONEDDS_URI", unset_env)
                    out_exe = pathlib.Path(cmd[cmd.index("-Output") + 1])
                    out_dir = out_exe.parent
                    seen_out_dirs.append(out_dir)
                    out_dir.mkdir(parents=True, exist_ok=True)
                    (out_dir / "build.log").write_text(f"build-{marker}", encoding="utf-8")
                    (out_dir / "summary.json").write_text(json.dumps({"marker": marker}), encoding="utf-8")
                    (out_dir / "player-1.log").write_text(f"player-{marker}\nRMW: rmw_fastrtps_cpp\n", encoding="utf-8")
                    return rc
                return _run

            a1, a2 = root / "ev" / "attempt-1", root / "ev" / "attempt-2"
            with mock.patch.object(vu, "ensure_prepared_host", return_value={"zipSha256": "a" * 64}), \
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
            self.assertIn("player-fail1", (a1 / "player-artifacts" / "player-1.log").read_text(encoding="utf-8"))
            self.assertEqual((a1 / "player-artifacts" / "build.log").read_text(encoding="utf-8"), "build-fail1")
            self.assertEqual(json.loads((a1 / "player-artifacts" / "summary.json").read_text(encoding="utf-8")), {"marker": "fail1"})
            self.assertIn("player-pass2", (a2 / "player-artifacts" / "player-1.log").read_text(encoding="utf-8"))

    def test_relative_paths_normalized_and_unity_version_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            zp = root / "jazzy" / "a.zip"
            zp.parent.mkdir(parents=True)
            zp.write_bytes(b"zipdata")
            matrix = _mini_matrix()
            matrix_path = root / "matrix.json"
            matrix_path.write_text(json.dumps({"items": matrix}), encoding="utf-8")
            seen: list[tuple[pathlib.Path, pathlib.Path, pathlib.Path]] = []

            def fake_dispatch(item, args, zip_path, zip_sha, test_commit, attempt_dir, attempt_num, attempt_log):
                seen.append((args.scratch_root, zip_path, attempt_dir))
                return 0, ["fake"], {"ok": True}

            old_cwd = os.getcwd()
            os.chdir(root)
            try:
                argv = [
                    "--release-tag", "v1.3.0-rc.1",
                    "--artifact-root", ".",
                    "--r2fu-root", ".",
                    "--scratch-root", ".\\.build\\rv",
                    "--matrix", "matrix.json",
                    "--unity-windows-editor", "u0.exe",
                    "--unity-host-editor", "u6.exe",
                ]
                with mock.patch.object(rv, "_dispatch_item", side_effect=fake_dispatch), \
                        mock.patch.object(rv, "detect_actual_unity_version", return_value="6000.0.99f1"), \
                        mock.patch.object(rv, "git_fingerprint", return_value="deadbeef"):
                    rc = rv.main(argv)
                self.assertEqual(rc, 1)
                self.assertEqual(len(seen), 1)
                self.assertTrue(seen[0][0].is_absolute())
                self.assertTrue(seen[0][1].is_absolute())
                self.assertTrue(seen[0][2].is_absolute())
                self.assertIn("/sn/", seen[0][1].as_posix())
                self.assertFalse(seen[0][1].exists())
                ledger = json.loads((root / "evidence" / "verification-ledger.json").read_text(encoding="utf-8"))
                self.assertEqual(ledger["items"]["item-b"]["status"], "FAIL")
                self.assertIn("Unity Editor version mismatch", ledger["items"]["item-b"]["attempts"][0]["details"]["error"])
            finally:
                os.chdir(old_cwd)

    def test_player_smoke_rejects_zip_hash_and_rmw_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            item = {"id": "smoke-j", "kind": "player_smoke", "platform": "windows_x86_64", "distro": "jazzy", "rmw": "rmw_fastrtps_cpp", "backend": "mono"}
            attempt_dir = root / "att"
            def write_summary(payload):
                def _run(cmd, log_path, *, cwd, env=None, unset_env=(), timeout_seconds=None):
                    sc = pathlib.Path(cmd[cmd.index("--scratch-root") + 1])
                    sc.mkdir(parents=True, exist_ok=True)
                    plog = sc / "unity-player-run.log"
                    plog.write_text("RMW: rmw_cyclonedds_cpp\n", encoding="utf-8")
                    (sc / "validation-summary.json").write_text(json.dumps({**payload, "logs": {"unityPlayerRun": str(plog)}}), encoding="utf-8")
                    seen_scratches.append(sc)
                    return 0
                return _run

            seen_scratches: list[pathlib.Path] = []
            with mock.patch.object(vu, "wait_for_idle_toolchain", return_value=None):
                with mock.patch.object(vu, "run_cmd", side_effect=write_summary({"verdict": "PASS", "zipSha256": "b" * 64})):
                    rc1, _, m1 = vu.run_player_smoke(
                        item, zip_path=root / "z.zip", zip_sha256="a" * 64, unity_editor=root / "Unity.exe",
                        scratch_root=root / "sc", attempt_dir=attempt_dir, attempt_num=1,
                        attempt_log=attempt_dir / "a.log", ros2_windows_root=root, wsl2_distro="Ubuntu", zenoh_port=None,
                    )
                self.assertNotEqual(rc1, 0)
                self.assertIn("zipSha256 mismatch", m1["error"])
                with mock.patch.object(vu, "run_cmd", side_effect=write_summary({"verdict": "PASS", "zipSha256": "a" * 64})):
                    rc2, _, m2 = vu.run_player_smoke(
                        item, zip_path=root / "z.zip", zip_sha256="a" * 64, unity_editor=root / "Unity.exe",
                        scratch_root=root / "sc", attempt_dir=attempt_dir, attempt_num=1,
                        attempt_log=attempt_dir / "a.log", ros2_windows_root=root, wsl2_distro="Ubuntu", zenoh_port=None,
                    )
                self.assertNotEqual(rc2, 0)
                self.assertIn("RMW mismatch", m2["error"])
                self.assertNotEqual(seen_scratches[0], seen_scratches[1])

    def test_rmw_env_override_and_pe_unity_version_parser(self) -> None:
        env, unset = ve.rmw_env_override("rmw_fastrtps_cpp")
        self.assertEqual(env, {"RMW_IMPLEMENTATION": "rmw_fastrtps_cpp"})
        self.assertEqual(set(unset), set(ve.STALE_RMW_ENV_VARS))
        z_env, z_unset = ve.rmw_env_override("rmw_zenoh_cpp")
        self.assertEqual(z_env, {"RMW_IMPLEMENTATION": "rmw_zenoh_cpp"})
        self.assertEqual(set(z_unset), set(ve.STALE_RMW_ENV_VARS))
        merged = ve.apply_env_overrides({"CYCLONEDDS_URI": "file:///bad.xml", "RMW_IMPLEMENTATION": "rmw_zenoh_cpp"}, env, unset)
        self.assertEqual(merged, {"RMW_IMPLEMENTATION": "rmw_fastrtps_cpp"})
        with tempfile.TemporaryDirectory() as directory:
            exe = pathlib.Path(directory) / "wrong-dir" / "Unity.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"mz")
            fake_proc = mock.Mock(returncode=0, stdout="6000.3.14f1_d68c3f99a318\n", stderr="")
            with mock.patch.object(ve.os, "name", "nt"), mock.patch.object(ve.subprocess, "run", return_value=fake_proc):
                self.assertEqual(ve.detect_actual_unity_version(exe), "6000.3.14f1")

    def test_verify_ledger_checks_test_commit_cleanliness_unity_and_last_attempt(self) -> None:
        matrix = _mini_matrix()
        digests = {"jazzy/a.zip": "1" * 64}
        ledger = vl.empty_ledger("v1.3.0-rc.1", vl.DEFAULT_MATRIX_PATH)
        for item in matrix:
            vl.record_attempt(ledger, str(item["id"]), {
                "status": "PASS", "exitCode": 0, "zipSha256": "1" * 64,
                "itemDefinitionSha256": vl.item_definition_sha256(item),
                "unityVersion": item["unityVersion"], "testSourceCommit": "release:aaa-dirty-bbb|r2fu:ccc",
            })
        p_dirty = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1", require_clean_test_source=True)
        self.assertTrue(any("dirty or unknown" in p for p in p_dirty))
        p_commit = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1", expected_test_source_commit="release:new|r2fu:ccc")
        self.assertTrue(any("testSourceCommit mismatch" in p for p in p_commit))
        ledger["items"]["item-b"]["unityVersion"] = "6000.9.0f1"
        p_unity = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertTrue(any("Unity version mismatch" in p for p in p_unity))
        ledger["items"]["item-b"]["unityVersion"] = "6000.0.74f1"
        ledger["items"]["item-b"]["attempts"][-1]["exitCode"] = 1
        p_last = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertTrue(any("exitCode is 1" in p for p in p_last))

    def test_linux_inventory_blocks_unexpected_added_so_unless_allowlisted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            prev_lin, cur_lin = root / "prev.zip", root / "cur.zip"
            with zipfile.ZipFile(prev_lin, "w") as zf:
                zf.writestr("Ros2ForUnity/Plugins/Linux/x86_64/libfoo.so", b"so")
            with zipfile.ZipFile(cur_lin, "w") as zf:
                zf.writestr("Ros2ForUnity/Plugins/Linux/x86_64/libfoo.so", b"so")
                zf.writestr("Ros2ForUnity/Plugins/Linux/x86_64/libextra.so", b"extra")
            lin_sha = hashlib.sha256(prev_lin.read_bytes()).hexdigest()
            lin_item = {"id": "inv-lin", "distro": "jazzy", "platform": "ubuntu_wsl2_x86_64"}
            cfg_path = root / "baseline.json"
            cfg_path.write_text(json.dumps({"localDir": "x", "sha256": {}}), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Unexpected Linux native inventory delta"):
                vnu._run_inventory_diff(
                    lin_item, artifact_root=root, zip_path=cur_lin, baseline_config=cfg_path,
                    previous_linux_zip=prev_lin, previous_linux_zip_sha256=lin_sha, log_path=root / "l1.log",
                )
            cfg_path.write_text(json.dumps({
                "localDir": "x", "sha256": {},
                "linuxExpectedAdded": {"jazzy": ["Ros2ForUnity/Plugins/Linux/x86_64/libextra.so"]},
            }), encoding="utf-8")
            rep = vnu._run_inventory_diff(
                lin_item, artifact_root=root, zip_path=cur_lin, baseline_config=cfg_path,
                previous_linux_zip=prev_lin, previous_linux_zip_sha256=lin_sha, log_path=root / "l2.log",
            )
            self.assertEqual(rep["unexpectedAdded"], [])
            self.assertEqual(rep["added"], ["Ros2ForUnity/Plugins/Linux/x86_64/libextra.so"])

    def test_unity_actions_requires_all_four_named_editmode_tests(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            probe_dir = root / "r2fu" / "tests" / "UnityTestHost" / "Probes" / "ReleaseFeatures"
            probe_dir.mkdir(parents=True)
            for sub in ("Probe", "Editor"):
                (root / "sc" / "h" / "jazzy" / "Assets" / sub).mkdir(parents=True)
            for name in (
                "R2FU.ReleaseFeatures.EditMode.asmdef",
                "ReleaseActionWakeEditModeTests.cs",
                "ReleaseActionPlayerProbe.cs",
                "ReleaseActionPlayerProbe.Interop.cs",
                "ReleaseActionPlayerBuilder.cs",
            ):
                (probe_dir / name).write_text("// stub\n", encoding="utf-8")
            attempt_dir = root / "att"
            attempt_dir.mkdir()
            # Only 2 of the 4 expected EditMode tests passed: must fail.
            (attempt_dir / "EditMode-Actions.xml").write_text(
                '<test-run total="2" passed="2" failed="0" skipped="0" inconclusive="0">'
                '<test-case fullname="ReleaseActionWakeEditModeTests.Ros2NodeActionSyncAsyncAndCancel" result="Passed" />'
                '<test-case fullname="ReleaseActionWakeEditModeTests.WakeSpinInterruptsWaitPromptly" result="Passed" />'
                '</test-run>',
                encoding="utf-8",
            )
            (attempt_dir / "EditMode-Actions.log").write_text("RMW: rmw_fastrtps_cpp\n", encoding="utf-8")
            item = {"id": "actions-unity-jazzy-windows", "distro": "jazzy", "rmw": "rmw_fastrtps_cpp"}
            with mock.patch.object(vf, "ensure_prepared_host", return_value={"zipSha256": "a" * 64}), \
                    mock.patch.object(vf, "wait_for_idle_toolchain", return_value=None), \
                    mock.patch.object(vf, "run_cmd", return_value=0):
                rc, _, meta = vf.run_unity_actions_item(
                    item, r2fu_root=root / "r2fu", zip_path=root / "z.zip", zip_sha256="a" * 64,
                    test_source_commit="c1", unity_editor=root / "Unity.exe",
                    scratch_root=root / "sc", attempt_dir=attempt_dir, attempt_num=1, attempt_log=attempt_dir / "a.log",
                )
            self.assertNotEqual(rc, 0)
            self.assertIn("FixedArraysValidationAndRoundtrip", meta["missingTests"])
            self.assertIn("WStringsReuseAndEmojiRoundtrip", meta["missingTests"])

    def test_f12_rejects_stale_or_overlapping_endpoint_gids(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            probe_dir = root / "r2fu" / "tests" / "UnityTestHost" / "Probes" / "DomainReload"
            probe_dir.mkdir(parents=True)
            (root / "sc" / "h" / "jazzy" / "Assets" / "Tests" / "EditMode").mkdir(parents=True)
            (probe_dir / "B6CrossProcessReloadProbe.cs").write_text("// stub\n", encoding="utf-8")
            (probe_dir / "handshake_observer.py").write_text("# stub\n", encoding="utf-8")
            attempt_dir = root / "att"
            attempt_dir.mkdir()
            signal_dir = root / "sc" / "sig" / "jazzy"
            (signal_dir / "tmp").mkdir(parents=True)
            (signal_dir / "observer_ready").write_text("ready", encoding="utf-8")
            (attempt_dir / "EditMode-F12.xml").write_text(
                '<test-run total="1" passed="1" failed="0" skipped="0" inconclusive="0" />', encoding="utf-8"
            )
            (attempt_dir / "EditMode-F12.log").write_text("RMW: rmw_fastrtps_cpp\n", encoding="utf-8")
            (attempt_dir / "observer.json").write_text(json.dumps({
                "stage": "finished", "maxPublishersAfterReload": 1,
                "preGids": ["aa", "bb"], "postGids": ["aa"], "staleGidSeenAfterReload": True,
            }), encoding="utf-8")
            fake_proc = mock.Mock(returncode=0)
            fake_proc.poll.return_value = 0
            fake_proc.wait.return_value = 0
            item = {"id": "f12-jazzy-windows", "distro": "jazzy", "rmw": "rmw_fastrtps_cpp"}

            def fake_popen(*args, **kwargs):
                signal_dir.mkdir(parents=True, exist_ok=True)
                (signal_dir / "observer_ready").write_text("ready", encoding="utf-8")
                return fake_proc

            with mock.patch.object(vu, "ensure_prepared_host", return_value={"zipSha256": "a" * 64}), \
                    mock.patch.object(vu, "wait_for_idle_toolchain", return_value=None), \
                    mock.patch.object(vu, "run_cmd", return_value=0), \
                    mock.patch.object(vu.subprocess, "Popen", side_effect=fake_popen):
                rc, _, meta = vu.run_f12_item(
                    item, r2fu_root=root / "r2fu", zip_path=root / "z.zip", zip_sha256="a" * 64,
                    test_source_commit="c1", unity_editor=root / "Unity.exe",
                    scratch_root=root / "sc", attempt_dir=attempt_dir, attempt_log=attempt_dir / "a.log",
                )
            self.assertNotEqual(rc, 0)
            self.assertIn("GID verification failed", meta["error"])


if __name__ == "__main__":
    unittest.main()
