#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for the release verification matrix, ledger, runner, and publisher gate."""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[2]
VALIDATE_DIR = SCRIPTS_ROOT / "validate"
RELEASE_TEST_DIR = SCRIPTS_ROOT / "tests" / "release"
for _p in (str(VALIDATE_DIR), str(RELEASE_TEST_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import _verification_env as ve  # noqa: E402
import _verification_ledger as vl  # noqa: E402
import _verification_unity as vu  # noqa: E402
import run_release_verification as rv  # noqa: E402
from _publish_release_test_helpers import (  # noqa: E402
    load_module as load_publisher,
    write_all_artifacts,
    write_passing_verification_ledger,
)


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


class ReleaseVerificationTests(unittest.TestCase):
    def test_matrix_counts_and_uniqueness(self) -> None:
        items = vl.load_matrix()
        self.assertEqual(len(items), 64)
        by_kind: dict[str, int] = {}
        for item in items:
            by_kind[str(item["kind"])] = by_kind.get(str(item["kind"]), 0) + 1
        self.assertEqual(by_kind["player_smoke"], 18)
        self.assertEqual(by_kind["f12_domain_reload"], 3)
        self.assertEqual(by_kind["unity_actions"], 7)
        self.assertEqual(by_kind["rclpy_action_interop"], 4)
        self.assertEqual(by_kind["player_rclpy_action_interop"], 2)
        self.assertEqual(by_kind["unity_host_editmode"], 3)
        self.assertEqual(by_kind["unity_host_playmode"], 3)
        self.assertEqual(by_kind["unity_host_player"], 6)
        self.assertEqual(by_kind["archive_metadata"], 4)
        self.assertEqual(by_kind["inventory_diff"], 4)
        self.assertEqual(by_kind["openssl"], 3)
        self.assertEqual(by_kind["native_load"], 3)
        self.assertEqual(by_kind["kit_gate"], 3)
        self.assertEqual(by_kind["linux_closure_rpath"], 1)

    def test_missing_failed_hash_mismatch_and_unexplained_skip_rejected(self) -> None:
        matrix = _mini_matrix()
        def_a = vl.item_definition_sha256(matrix[0])
        def_b = vl.item_definition_sha256(matrix[1])
        digests = {"jazzy/a.zip": "1" * 64}
        ledger = vl.empty_ledger("v1.3.0-rc.1", vl.DEFAULT_MATRIX_PATH)

        # Missing items
        problems = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertEqual(len(problems), 2)
        self.assertTrue(any("item-a: missing" in p for p in problems))
        self.assertTrue(any("item-b: missing" in p for p in problems))

        # Failed item + hash mismatch
        vl.record_attempt(ledger, "item-a", {"status": "PASS", "zipSha256": "2" * 64, "itemDefinitionSha256": def_a, "testSourceCommit": "c1"})
        vl.record_attempt(ledger, "item-b", {"status": "FAIL", "zipSha256": "1" * 64, "itemDefinitionSha256": def_b, "testSourceCommit": "c1"})
        problems = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertTrue(any("SHA-256 mismatch" in p for p in problems))
        self.assertTrue(any("recorded status is FAIL" in p for p in problems))

        # Unexplained skip rejected both on record and on verify
        with self.assertRaisesRegex(ValueError, "non-empty skipReason"):
            vl.record_attempt(ledger, "item-b", {"status": "SKIP", "skipReason": "   "})
        ledger["items"]["item-b"] = {"status": "SKIP", "skipReason": ""}
        problems = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertTrue(any("SKIP entry has no reason" in p for p in problems))

        # Explained skip without matching zipSha256 rejected (stale skip after ZIP change).
        vl.record_attempt(ledger, "item-a", {"status": "PASS", "zipSha256": "1" * 64, "itemDefinitionSha256": def_a, "testSourceCommit": "c1"})
        vl.record_attempt(ledger, "item-b", {"status": "SKIP", "skipReason": "Hardware unavailable", "zipSha256": "9" * 64, "itemDefinitionSha256": def_b})
        problems = vl.verify_ledger(ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1")
        self.assertTrue(any("SKIP entry ZIP SHA-256 mismatch" in p for p in problems))

        # Explained skip bound to current zipSha256 and item definition accepted when other item matches hash.
        vl.record_attempt(ledger, "item-b", {
            "status": "SKIP", "skipReason": "Hardware unavailable",
            "zipSha256": "1" * 64, "itemDefinitionSha256": def_b,
        })
        problems = vl.verify_ledger(
            ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1"
        )
        # Note: item-a has no exitCode: 0 in the minimal dict above, verify full contract below.
        vl.record_attempt(ledger, "item-a", {
            "status": "PASS", "exitCode": 0, "zipSha256": "1" * 64,
            "itemDefinitionSha256": def_a, "testSourceCommit": "c1",
        })
        problems = vl.verify_ledger(
            ledger=ledger, matrix_items=matrix, expected_digests_by_zip=digests, release_tag="v1.3.0-rc.1"
        )
        self.assertEqual(problems, [])

    def test_resume_and_failure_history_preservation(self) -> None:
        ledger = vl.empty_ledger("v1.3.0-rc.1", vl.DEFAULT_MATRIX_PATH)
        def_a = vl.item_definition_sha256(_mini_matrix()[0])
        vl.record_attempt(ledger, "item-a", {"status": "FAIL", "zipSha256": "a" * 64, "itemDefinitionSha256": def_a, "testSourceCommit": "c1", "error": "boom"})
        self.assertFalse(vl.can_resume_item(ledger, "item-a", expected_zip_sha256="a" * 64, expected_test_source_commit="c1", expected_item_def_sha256=def_a))
        vl.record_attempt(ledger, "item-a", {"status": "PASS", "zipSha256": "a" * 64, "itemDefinitionSha256": def_a, "testSourceCommit": "c1"})
        entry = ledger["items"]["item-a"]
        self.assertEqual(len(entry["attempts"]), 2)
        self.assertEqual(entry["attempts"][0]["status"], "FAIL")
        self.assertEqual(entry["attempts"][1]["status"], "PASS")
        self.assertIn("Recovered after 1 prior failed attempt", entry["attempts"][1]["recoveryNote"])
        self.assertTrue(vl.can_resume_item(ledger, "item-a", expected_zip_sha256="a" * 64, expected_test_source_commit="c1", expected_item_def_sha256=def_a))
        self.assertFalse(vl.can_resume_item(ledger, "item-a", expected_zip_sha256="b" * 64, expected_test_source_commit="c1", expected_item_def_sha256=def_a))
        self.assertFalse(vl.can_resume_item(ledger, "item-a", expected_zip_sha256="a" * 64, expected_test_source_commit="c2", expected_item_def_sha256=def_a))
        self.assertFalse(vl.can_resume_item(ledger, "item-a", expected_zip_sha256="a" * 64, expected_test_source_commit="c1", expected_item_def_sha256="0" * 64))

    def test_check_only_returns_nonzero_when_item_missing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            zip_path = root / "jazzy" / "a.zip"
            zip_path.parent.mkdir(parents=True)
            zip_path.write_bytes(b"zipdata")
            digest = hashlib.sha256(b"zipdata").hexdigest()
            matrix = _mini_matrix()
            matrix_path = root / "matrix.json"
            matrix_path.write_text(json.dumps({"items": matrix}), encoding="utf-8")
            ledger = vl.empty_ledger("v1.3.0-rc.1", matrix_path)
            vl.record_attempt(ledger, "item-a", {
                "status": "PASS", "zipSha256": digest,
                "itemDefinitionSha256": vl.item_definition_sha256(matrix[0]),
                "testSourceCommit": "c1",
            })
            ledger_path = root / "evidence" / "verification-ledger.json"
            vl.save_ledger(ledger_path, ledger)
            with mock.patch.object(rv, "git_fingerprint", return_value="deadbeef"):
                rc = rv.main([
                    "--release-tag", "v1.3.0-rc.1",
                    "--artifact-root", str(root),
                    "--r2fu-root", str(root),
                    "--unity-windows-editor", str(root / "u0.exe"),
                    "--unity-host-editor", str(root / "u6.exe"),
                    "--matrix", str(matrix_path),
                    "--ledger", str(ledger_path),
                    "--check-only",
                ])
            self.assertEqual(rc, 1)

    def test_inner_vstest_counts_english_and_german(self) -> None:
        de_log = "\n".join([
            "  Übersprungen ReadyOnlyDispatchSkipsIdleClientAndServiceTake [82 ms]",
            "  Übersprungen UnixTest1 [< 1 ms]",
            "  Übersprungen UnixTest2 [< 1 ms]",
            "  Übersprungen UnixTest3 [< 1 ms]",
            "  Übersprungen UnixTest4 [< 1 ms]",
            "  Übersprungen UnixTest5 [< 1 ms]",
            "  Übersprungen WaitSetCompactsDisposedSubscriptionBeforeRegistration [37 ms]",
            "  Übersprungen WaitSetDispatchesReadySubscriptionWithoutDispatchingIdleSubscription [36 ms]",
            "  Übersprungen WaitTimeoutDispatchesNoCallbacks [3 ms]",
            "Bestanden!   : Fehler:     0, erfolgreich:   289, übersprungen:     5, gesamt:   294, Dauer: 36 s - ros2cs_tests.dll",
        ])
        self.assertEqual(
            vl.parse_vstest_inner_counts(de_log),
            {"total": 294, "passed": 289, "failed": 0, "skipped": 5, "inconclusive": 4},
        )
        en_log = "\n".join([
            "  Skipped WinTest1 [1 ms]",
            "Passed!  - Failed:     0, Passed:   270, Skipped:    28, Total:   298, Duration: 23 s - ros2cs_tests.dll",
        ])
        self.assertEqual(
            vl.parse_vstest_inner_counts(en_log),
            {"total": 298, "passed": 270, "failed": 0, "skipped": 28, "inconclusive": 0},
        )

    def test_publisher_blocks_missing_or_invalid_verification_before_attestation(self) -> None:
        import verify_r2fu_windows_native_loads
        with mock.patch.object(
            verify_r2fu_windows_native_loads, "verify_native_dll_loads", return_value={"checked": 1, "failed": 0}
        ), tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            artifacts = root / "artifacts"
            pub = load_publisher()
            write_all_artifacts(pub, artifacts, release_tag="v1.3.0", ros2cs_sha="a" * 40, ros2_for_unity_sha="b" * 40)
            att = root / "att.json"
            ledger_path = artifacts / "evidence" / vl.DEFAULT_LEDGER_FILENAME
            ledger_path.unlink()
            with self.assertRaisesRegex(RuntimeError, "Verification results file not found"):
                pub.main([
                    "--artifact-root", str(artifacts), "--release-tag", "v1.3.0",
                    "--expected-test-source-commit", "release:fixture|r2fu:fixture",
                    "--write-attestation", str(att),
                ])
            self.assertFalse(att.exists())

            # Write ledger with one failed item; must still refuse.
            ledger_path = write_passing_verification_ledger(artifacts, release_tag="v1.3.0")
            data = json.loads(ledger_path.read_text(encoding="utf-8"))
            data["items"]["smoke-jazzy-win-cyclone-mono"]["status"] = "FAIL"
            ledger_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "smoke-jazzy-win-cyclone-mono: recorded status is FAIL"):
                pub.main([
                    "--artifact-root", str(artifacts), "--release-tag", "v1.3.0",
                    "--expected-test-source-commit", "release:fixture|r2fu:fixture",
                    "--write-attestation", str(att),
                ])
            self.assertFalse(att.exists())

            # Tamper hash binding in ledger; must still refuse.
            write_passing_verification_ledger(artifacts, release_tag="v1.3.0")
            data = json.loads(ledger_path.read_text(encoding="utf-8"))
            data["items"]["smoke-humble-win-fastdds-mono"]["zipSha256"] = "0" * 64
            ledger_path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "smoke-humble-win-fastdds-mono: ZIP SHA-256 mismatch"):
                pub.main([
                    "--artifact-root", str(artifacts), "--release-tag", "v1.3.0",
                    "--expected-test-source-commit", "release:fixture|r2fu:fixture",
                    "--write-attestation", str(att),
                ])
            self.assertFalse(att.exists())

            # Missing --expected-test-source-commit or mismatched clean commit must refuse.
            write_passing_verification_ledger(artifacts, release_tag="v1.3.0")
            with self.assertRaisesRegex(SystemExit, "requires --expected-test-source-commit"):
                pub.main(["--artifact-root", str(artifacts), "--release-tag", "v1.3.0", "--write-attestation", str(att)])
            with self.assertRaisesRegex(RuntimeError, "testSourceCommit mismatch"):
                pub.main([
                    "--artifact-root", str(artifacts), "--release-tag", "v1.3.0",
                    "--expected-test-source-commit", "release:other|r2fu:other",
                    "--write-attestation", str(att),
                ])
            self.assertFalse(att.exists())

    def test_runner_worker_is_tracked_and_wait_times_out(self) -> None:
        self.assertIn("Runner.Worker.exe", ve.FOREIGN_PROC_NAMES)
        with mock.patch.object(ve, "list_active_processes", return_value=[("Runner.Worker.exe", "1234")]), \
                mock.patch.object(ve.os, "name", "nt"), \
                mock.patch.object(ve.time, "sleep", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Runner.Worker.exe"):
                ve.wait_for_idle_toolchain(poll_seconds=0.0, max_wait_seconds=0.0)

    def test_attempt_dirs_preserve_logs_and_exceptions_continue(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            zp = root / "jazzy" / "a.zip"
            zp.parent.mkdir(parents=True)
            zp.write_bytes(b"zipdata")
            matrix_path = root / "matrix.json"
            matrix_path.write_text(json.dumps({"items": _mini_matrix()}), encoding="utf-8")
            ledger_path = root / "ev" / "verification-ledger.json"
            calls: list[tuple[str, int, pathlib.Path]] = []

            def fake_dispatch(item, args, zip_path, zip_sha, test_commit, attempt_dir, attempt_num, attempt_log):
                calls.append((str(item["id"]), attempt_num, attempt_dir))
                attempt_dir.mkdir(parents=True, exist_ok=True)
                attempt_log.write_text(f"log-{item['id']}-{attempt_num}", encoding="utf-8")
                (attempt_dir / "validation-summary.json").write_text(json.dumps({"attempt": attempt_num}), encoding="utf-8")
                if item["id"] == "item-a" and attempt_num == 1:
                    raise RuntimeError("Timed out waiting for active processes: ['Runner.Worker.exe']")
                return 0, ["fake"], {"ok": True}

            base_args = [
                "--release-tag", "v1.3.0-rc.1",
                "--artifact-root", str(root),
                "--r2fu-root", str(root),
                "--unity-windows-editor", r"C:\Unity\6000.0.99f1\Editor\Unity.exe",
                "--unity-host-editor", r"C:\Unity\6000.3.99f1\Editor\Unity.exe",
                "--matrix", str(matrix_path),
                "--evidence-dir", str(root / "ev"),
                "--ledger", str(ledger_path),
            ]
            with mock.patch.object(rv, "_dispatch_item", side_effect=fake_dispatch), \
                    mock.patch.object(rv, "detect_actual_unity_version", return_value="6000.0.74f1"), \
                    mock.patch.object(rv, "git_fingerprint", return_value="deadbeef"):
                rc1 = rv.main(base_args)
                self.assertEqual(rc1, 1)
                # Both items must have run even though item-a raised an exception.
                self.assertEqual([c[0] for c in calls], ["item-a", "item-b"])
                rc2 = rv.main([*base_args, "--resume"])
                self.assertEqual(rc2, 0)

            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(len(ledger["items"]["item-a"]["attempts"]), 2)
            self.assertEqual(ledger["items"]["item-a"]["attempts"][0]["status"], "FAIL")
            self.assertEqual(ledger["items"]["item-a"]["attempts"][1]["status"], "PASS")
            self.assertEqual(ledger["items"]["item-b"]["attempts"][0]["unityVersion"], "6000.0.74f1")
            self.assertEqual(ledger["items"]["item-b"]["attempts"][0]["expectedUnityVersion"], "6000.0.74f1")
            # Attempt-1 logs must remain intact after attempt-2 ran.
            a1 = root / "ev" / "items" / "item-a" / "attempt-1" / "validation-summary.json"
            a2 = root / "ev" / "items" / "item-a" / "attempt-2" / "validation-summary.json"
            self.assertEqual(json.loads(a1.read_text(encoding="utf-8")), {"attempt": 1})
            self.assertEqual(json.loads(a2.read_text(encoding="utf-8")), {"attempt": 2})

    def test_dirty_fingerprint_changes_on_untracked_content_edit(self) -> None:
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            repo = pathlib.Path(directory)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
            tracked = repo / "a.txt"
            tracked.write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
            clean_fp = rv.git_fingerprint(repo)
            untracked = repo / "probe.py"
            untracked.write_text("x = 1\n", encoding="utf-8")
            dirty_fp_1 = rv.git_fingerprint(repo)
            untracked.write_text("x = 2\n", encoding="utf-8")
            dirty_fp_2 = rv.git_fingerprint(repo)
            self.assertNotEqual(clean_fp, dirty_fp_1)
            self.assertNotEqual(dirty_fp_1, dirty_fp_2)

    def test_unity_host_editmode_rejects_skipped_or_inconclusive_tests(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            item = {
                "id": "host-jazzy-editmode", "kind": "unity_host_editmode",
                "distro": "jazzy", "backend": "editor", "platform": "windows_x86_64",
            }
            for skipped, inconclusive in ((1, 0), (0, 1)):
                attempt_dir = root / f"s{skipped}_i{inconclusive}"
                attempt_dir.mkdir()
                (attempt_dir / "EditMode.xml").write_text(
                    f'<test-run total="14" passed="{14 - skipped - inconclusive}" failed="0" '
                    f'skipped="{skipped}" inconclusive="{inconclusive}" />',
                    encoding="utf-8",
                )
                with mock.patch.object(vu, "ensure_prepared_host", return_value={"zipSha256": "a" * 64}), \
                        mock.patch.object(vu, "wait_for_idle_toolchain", return_value=None), \
                        mock.patch.object(vu, "run_cmd", return_value=0):
                    rc, _, meta = vu.run_unity_host_item(
                        item, r2fu_root=root, zip_path=root / "z.zip", zip_sha256="a" * 64,
                        test_source_commit="c1", unity_editor=root / "Unity.exe",
                        scratch_root=root / "sc", attempt_dir=attempt_dir,
                        attempt_num=1, attempt_log=attempt_dir / "a.log",
                    )
                self.assertNotEqual(rc, 0)
                self.assertEqual(meta["counts"]["skipped"], skipped)
                self.assertEqual(meta["counts"]["inconclusive"], inconclusive)

    def test_run_cmd_timeout_terminates_process_tree_and_records_log(self) -> None:
        import os
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            pid_file = root / "grandchild.pid"
            script = (
                "import pathlib, subprocess, sys, time\n"
                "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(gc.pid), encoding='utf-8')\n"
                "print('child-started', flush=True)\n"
                "time.sleep(60)\n"
            )
            log_path = root / "timeout.log"
            rc = vu.run_cmd([sys.executable, "-u", "-c", script], log_path, cwd=root, timeout_seconds=1.2)
            self.assertEqual(rc, 124)
            text = log_path.read_text(encoding="utf-8")
            self.assertIn("child-started", text)
            self.assertIn("TIMEOUT after 1.2s", text)
            self.assertIn("exitCode=124", text)
            self.assertTrue(pid_file.is_file(), "grandchild pid file was not written before timeout")
            gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
            # Give the OS a moment to reap the terminated grandchild before asserting it is gone.
            alive = True
            for _ in range(20):
                if os.name == "nt":
                    out = subprocess.run(
                        ["tasklist", "/FI", f"PID eq {gc_pid}", "/FO", "CSV", "/NH"],
                        capture_output=True, text=True, check=False,
                    ).stdout
                    alive = f'"{gc_pid}"' in out
                else:
                    try:
                        os.kill(gc_pid, 0)
                        alive = True
                    except OSError:
                        alive = False
                if not alive:
                    break
                time.sleep(0.1)
            self.assertFalse(alive, f"grandchild PID {gc_pid} survived timeout cleanup")

    def test_unity_actions_player_run_uses_explicit_timeout(self) -> None:
        import _verification_features as vf
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            probe_dir = root / "r2fu" / "tests" / "UnityTestHost" / "Probes" / "ReleaseFeatures"
            probe_dir.mkdir(parents=True)
            for name in (
                "R2FU.ReleaseFeatures.EditMode.asmdef",
                "ReleaseActionWakeEditModeTests.cs",
                "ReleaseActionPlayerProbe.cs",
                "ReleaseActionPlayerProbe.Interop.cs",
                "ReleaseActionPlayerBuilder.cs",
            ):
                (probe_dir / name).write_text("// stub\n", encoding="utf-8")
            for sub in ("Probe", "Editor"):
                (root / "sc" / "h" / "jazzy" / "Assets" / sub).mkdir(parents=True)
            attempt_dir = root / "att"
            attempt_dir.mkdir()
            (attempt_dir / "EditMode-Actions.xml").write_text(
                '<test-run total="4" passed="4" failed="0" skipped="0" inconclusive="0">'
                + "".join(
                    f'<test-case fullname="ReleaseActionWakeEditModeTests.{n}" result="Passed" />'
                    for n in vf.EXPECTED_ACTIONS_EDITMODE_TESTS
                )
                + "</test-run>",
                encoding="utf-8",
            )
            (attempt_dir / "EditMode-Actions.log").write_text("RMW: rmw_fastrtps_cpp\n", encoding="utf-8")
            seen_timeouts: list[tuple[str, float | None]] = []

            def fake_run(cmd, log_path, *, cwd, env=None, unset_env=(), timeout_seconds=None):
                seen_timeouts.append((pathlib.Path(cmd[0]).name, timeout_seconds))
                if "-rvBuildPath" in cmd:
                    out = pathlib.Path(cmd[cmd.index("-rvBuildPath") + 1])
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(b"exe")
                    return 0
                if pathlib.Path(cmd[0]).name == "Probe.exe":
                    return 124
                return 0

            item = {"id": "actions-unity-jazzy-windows", "distro": "jazzy", "rmw": "rmw_fastrtps_cpp"}
            with mock.patch.object(vf, "ensure_prepared_host", return_value={"zipSha256": "a" * 64}), \
                    mock.patch.object(vf, "wait_for_idle_toolchain", return_value=None), \
                    mock.patch.object(vf, "run_cmd", side_effect=fake_run):
                rc, _, _ = vf.run_unity_actions_item(
                    item, r2fu_root=root / "r2fu", zip_path=root / "z.zip", zip_sha256="a" * 64,
                    test_source_commit="c1", unity_editor=root / "Unity.exe",
                    scratch_root=root / "sc", attempt_dir=attempt_dir, attempt_num=1, attempt_log=attempt_dir / "a.log",
                )
            self.assertEqual(rc, 124)
            self.assertEqual(seen_timeouts, [("Unity.exe", 900), ("Unity.exe", 1800), ("Probe.exe", 180)])


if __name__ == "__main__":
    unittest.main()
