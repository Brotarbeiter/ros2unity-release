#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Unified sequential release verification entrypoint driven by release_verification_matrix.json."""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import shutil
import subprocess
import sys
import traceback

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
SCRIPTS_ROOT = SCRIPT_DIR.parent
WORKSPACE_ROOT = SCRIPTS_ROOT.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _verification_action_interop import run_player_rclpy_action_interop  # noqa: E402
from _verification_env import RunnerOverlapWatcher, detect_actual_unity_version  # noqa: E402
from _verification_features import run_rclpy_action_interop, run_unity_actions_item  # noqa: E402
from _verification_ledger import (  # noqa: E402
    DEFAULT_LEDGER_FILENAME,
    DEFAULT_MATRIX_PATH,
    can_resume_item,
    item_definition_sha256,
    load_ledger,
    load_matrix,
    now_iso,
    record_attempt,
    save_ledger,
    sha256_file,
    verify_ledger,
)
from _verification_non_unity import run_non_unity_check  # noqa: E402
from _verification_unity import run_f12_item, run_player_smoke, run_unity_host_item  # noqa: E402

NON_UNITY_KINDS = {
    "archive_metadata", "inventory_diff", "openssl", "native_load", "kit_gate", "linux_closure_rpath",
}


def git_fingerprint(repo: pathlib.Path) -> str:
    """Return HEAD SHA, plus a content hash of tracked and untracked changes when dirty."""
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    sha = head.stdout.strip() if head.returncode == 0 else "unknown"
    status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, check=False)
    if status.returncode != 0 or not status.stdout.strip():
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


def parse_skip_specs(specs: list[str]) -> dict[str, str]:
    skips: dict[str, str] = {}
    for spec in specs:
        if ":" not in spec:
            raise SystemExit(f"Invalid --skip value '{spec}'; expected '<id>:<reason>'.")
        item_id, reason = spec.split(":", 1)
        item_id, reason = item_id.strip(), reason.strip()
        if not item_id or not reason:
            raise SystemExit(f"Invalid --skip value '{spec}'; both id and non-empty reason are required.")
        skips[item_id] = reason
    return skips


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-tag", required=True, help="Release tag to verify (e.g. v1.3.0-rc.1).")
    parser.add_argument("--artifact-root", type=pathlib.Path, required=True, help="Versioned artifact root directory.")
    parser.add_argument("--r2fu-root", type=pathlib.Path, required=True, help="ros2-for-unity checkout root.")
    parser.add_argument("--unity-windows-editor", type=pathlib.Path, required=True, help="Unity Editor exe for Windows Player smokes.")
    parser.add_argument("--unity-host-editor", type=pathlib.Path, required=True, help="Unity Editor exe for UnityTestHost, F-12, Actions, and Linux smokes.")
    parser.add_argument("--evidence-dir", type=pathlib.Path, default=None, help="Defaults to <artifact-root>/evidence.")
    parser.add_argument("--ledger", type=pathlib.Path, default=None, help="Defaults to <evidence-dir>/verification-ledger.json.")
    parser.add_argument("--scratch-root", type=pathlib.Path, default=WORKSPACE_ROOT / ".build" / "rv")
    parser.add_argument("--matrix", type=pathlib.Path, default=DEFAULT_MATRIX_PATH)
    parser.add_argument("--ros2-windows-root", type=pathlib.Path, default=WORKSPACE_ROOT / "ros2-windows")
    parser.add_argument("--baseline-config", type=pathlib.Path, default=SCRIPT_DIR / "native_inventory_baseline.json")
    parser.add_argument("--previous-linux-zip", type=pathlib.Path, default=None)
    parser.add_argument("--previous-linux-zip-sha256", default=None, help="Trusted SHA-256 for --previous-linux-zip.")
    parser.add_argument("--wsl2-distro", default="Ubuntu")
    parser.add_argument("--zenoh-port", type=int, default=None)
    parser.add_argument("--expected-test-source-commit", default=None, help="Override expected testSourceCommit for --check-only and ledger verification.")
    parser.add_argument("--only", action="append", default=[], help="Matrix item id (repeatable or comma-separated).")
    parser.add_argument("--skip", action="append", default=[], help="Explicit skip '<id>:<reason>'.")
    parser.add_argument("--resume", action="store_true", help="Skip PASS items matching current ZIP SHA-256 and test commit.")
    parser.add_argument("--check-only", action="store_true", help="Validate ledger completeness without running checks.")
    parser.add_argument("--dry-run", action="store_true", help="Print the resolved sequential plan without running checks.")
    parser.add_argument("--no-check-after", action="store_true", help="Do not fail for unrun matrix items when using --only.")
    return parser.parse_args(argv)


def _select_editor(item: dict[str, object], args: argparse.Namespace) -> pathlib.Path | None:
    kind = str(item["kind"])
    if kind in NON_UNITY_KINDS or kind == "rclpy_action_interop":
        return None
    if kind == "player_smoke" and item["platform"] == "windows_x86_64":
        return args.unity_windows_editor
    return args.unity_host_editor


def _expected_digests(matrix_items: list[dict[str, object]], artifact_root: pathlib.Path) -> dict[str, str]:
    digests: dict[str, str] = {}
    for item in matrix_items:
        rel = str(item["zipRelativePath"]).replace("\\", "/")
        if rel in digests:
            continue
        zp = artifact_root / pathlib.PurePosixPath(rel)
        if zp.is_file():
            digests[rel] = sha256_file(zp)
    return digests


def _dispatch_item(
    item: dict[str, object],
    args: argparse.Namespace,
    zip_path: pathlib.Path,
    zip_sha: str,
    test_commit: str,
    attempt_dir: pathlib.Path,
    attempt_num: int,
    attempt_log: pathlib.Path,
) -> tuple[int, list[str], dict[str, object]]:
    kind = str(item["kind"])
    editor = _select_editor(item, args)
    if kind in NON_UNITY_KINDS:
        detail = run_non_unity_check(
            item, release_tag=args.release_tag, artifact_root=args.artifact_root, zip_path=zip_path,
            r2fu_root=args.r2fu_root, ros2_windows_root=args.ros2_windows_root, baseline_config=args.baseline_config,
            previous_linux_zip=args.previous_linux_zip, previous_linux_zip_sha256=args.previous_linux_zip_sha256,
            wsl2_distro=args.wsl2_distro, log_path=attempt_log,
        )
        if kind == "archive_metadata" and str(detail.get("sha256") or "").lower() != zip_sha.lower():
            return 4, [f"non_unity:{kind}:{item['id']}"], {**detail, "error": "archive_metadata SHA-256 diverged from snapshot."}
        if kind == "kit_gate" and str(detail.get("kitSha256") or "").lower() != zip_sha.lower():
            return 4, [f"non_unity:{kind}:{item['id']}"], {**detail, "error": "kit_gate SHA-256 diverged from snapshot."}
        return 0, [f"non_unity:{kind}:{item['id']}"], detail
    if kind == "player_smoke":
        assert editor is not None
        return run_player_smoke(
            item, zip_path=zip_path, zip_sha256=zip_sha, unity_editor=editor, scratch_root=args.scratch_root,
            attempt_dir=attempt_dir, attempt_num=attempt_num, attempt_log=attempt_log,
            ros2_windows_root=args.ros2_windows_root, wsl2_distro=args.wsl2_distro, zenoh_port=args.zenoh_port,
        )
    if kind in ("unity_host_editmode", "unity_host_playmode", "unity_host_player"):
        assert editor is not None
        return run_unity_host_item(
            item, r2fu_root=args.r2fu_root, zip_path=zip_path, zip_sha256=zip_sha, test_source_commit=test_commit,
            unity_editor=editor, scratch_root=args.scratch_root, attempt_dir=attempt_dir,
            attempt_num=attempt_num, attempt_log=attempt_log,
        )
    if kind == "f12_domain_reload":
        assert editor is not None
        return run_f12_item(
            item, r2fu_root=args.r2fu_root, zip_path=zip_path, zip_sha256=zip_sha, test_source_commit=test_commit,
            unity_editor=editor, scratch_root=args.scratch_root, attempt_dir=attempt_dir, attempt_log=attempt_log,
        )
    if kind == "unity_actions":
        assert editor is not None
        return run_unity_actions_item(
            item, r2fu_root=args.r2fu_root, zip_path=zip_path, zip_sha256=zip_sha, test_source_commit=test_commit,
            unity_editor=editor, scratch_root=args.scratch_root, attempt_dir=attempt_dir,
            attempt_num=attempt_num, attempt_log=attempt_log,
            ros2_windows_root=args.ros2_windows_root, wsl2_distro=args.wsl2_distro, zenoh_port=args.zenoh_port,
        )
    if kind == "rclpy_action_interop":
        return run_rclpy_action_interop(
            item, r2fu_root=args.r2fu_root, zip_path=zip_path, scratch_root=args.scratch_root,
            attempt_dir=attempt_dir, attempt_num=attempt_num, attempt_log=attempt_log,
            wsl2_distro=args.wsl2_distro,
        )
    if kind == "player_rclpy_action_interop":
        assert editor is not None
        return run_player_rclpy_action_interop(
            item, r2fu_root=args.r2fu_root, zip_path=zip_path, zip_sha256=zip_sha, test_source_commit=test_commit,
            unity_editor=editor, scratch_root=args.scratch_root, attempt_dir=attempt_dir,
            attempt_num=attempt_num, attempt_log=attempt_log, wsl2_distro=args.wsl2_distro,
        )
    raise ValueError(f"Unsupported matrix item kind: {kind}")


def _normalize_args(args: argparse.Namespace) -> None:
    args.artifact_root = args.artifact_root.resolve()
    args.r2fu_root = args.r2fu_root.resolve()
    args.unity_windows_editor = args.unity_windows_editor.resolve()
    args.unity_host_editor = args.unity_host_editor.resolve()
    args.evidence_dir = (args.evidence_dir or (args.artifact_root / "evidence")).resolve()
    args.ledger = (args.ledger or (args.evidence_dir / DEFAULT_LEDGER_FILENAME)).resolve()
    args.scratch_root = args.scratch_root.resolve()
    args.matrix = args.matrix.resolve()
    args.ros2_windows_root = args.ros2_windows_root.resolve()
    args.baseline_config = args.baseline_config.resolve()
    if args.previous_linux_zip is not None:
        args.previous_linux_zip = args.previous_linux_zip.resolve()


def _run_one(
    item: dict[str, object],
    args: argparse.Namespace,
    zip_path: pathlib.Path,
    zip_sha: str,
    evidence_dir: pathlib.Path,
    ledger: dict[str, object],
    test_commit: str,
) -> bool:
    item_id = str(item["id"])
    prior_count = len(ledger.get("items", {}).get(item_id, {}).get("attempts", []))
    attempt_num = prior_count + 1
    attempt_dir = evidence_dir / "items" / item_id / f"attempt-{attempt_num}"
    attempt_log = attempt_dir / f"attempt-{attempt_num}.log"
    editor = _select_editor(item, args)
    expected_unity = str(item["unityVersion"]) if item.get("unityVersion") is not None else None
    started_at = now_iso()
    item_def_sha = item_definition_sha256(item)
    actual_unity: str | None = None
    snap_dir = args.scratch_root / "sn" / f"{item_id}-a{attempt_num}"
    snap_zip = snap_dir / zip_path.name
    print(f"RUN {item_id} (attempt {attempt_num}) | {zip_path.name}", flush=True)
    with RunnerOverlapWatcher() as watcher:
        try:
            if editor is not None:
                actual_unity = detect_actual_unity_version(editor)
                if expected_unity is not None and actual_unity != expected_unity:
                    raise RuntimeError(f"Unity Editor version mismatch for {item_id}: actual='{actual_unity}', expected='{expected_unity}'.")
            if snap_dir.exists():
                shutil.rmtree(snap_dir)
            snap_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(zip_path, snap_zip)
            snap_sha = sha256_file(snap_zip)
            if snap_sha.lower() != zip_sha.lower():
                raise RuntimeError(f"Artifact ZIP changed before snapshot for {item_id}: expected={zip_sha}, snapshot={snap_sha}.")
            rc, cmd, detail = _dispatch_item(item, args, snap_zip, snap_sha, test_commit, attempt_dir, attempt_num, attempt_log)
        except Exception as exc:
            attempt_dir.mkdir(parents=True, exist_ok=True)
            attempt_log.write_text(f"{type(exc).__name__}: {exc}\n\n{traceback.format_exc()}", encoding="utf-8")
            rc, cmd, detail = 1, [f"exception:{item_id}"], {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            if snap_dir.exists():
                shutil.rmtree(snap_dir, ignore_errors=True)
    finished_at = now_iso()
    status = "PASS" if rc == 0 else "FAIL"
    record_attempt(ledger, item_id, {
        "status": status, "startedAt": started_at, "finishedAt": finished_at, "command": cmd,
        "exitCode": rc, "logPath": str(attempt_log), "attemptDir": str(attempt_dir),
        "zipSha256": zip_sha, "itemDefinitionSha256": item_def_sha,
        "unityVersion": actual_unity, "expectedUnityVersion": expected_unity,
        "rmw": item["rmw"], "testSourceCommit": test_commit,
        "ciOverlapDetected": bool(watcher.seen_pids), "ciRunnerPidsSeen": sorted(watcher.seen_pids),
        "details": detail,
    })
    print(f"{status} {item_id} (exit={rc})", flush=True)
    return rc == 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    _normalize_args(args)
    artifact_root, r2fu_root = args.artifact_root, args.r2fu_root
    evidence_dir, ledger_path = args.evidence_dir, args.ledger
    matrix_items = load_matrix(args.matrix)
    matrix_by_id = {str(item["id"]): item for item in matrix_items}

    only_ids = [part.strip() for raw in args.only for part in raw.split(",") if part.strip()]
    unknown = [item_id for item_id in only_ids if item_id not in matrix_by_id]
    if unknown:
        raise SystemExit(f"Unknown --only item id(s): {', '.join(unknown)}")
    skips = parse_skip_specs(args.skip)
    unknown_skips = [item_id for item_id in skips if item_id not in matrix_by_id]
    if unknown_skips:
        raise SystemExit(f"Unknown --skip item id(s): {', '.join(unknown_skips)}")

    selected = [matrix_by_id[i] for i in only_ids] if only_ids else matrix_items
    expected_digests = _expected_digests(matrix_items, artifact_root)
    ledger = load_ledger(ledger_path, release_tag=args.release_tag, matrix_path=args.matrix)
    if not ledger.get("releaseTag"):
        ledger["releaseTag"] = args.release_tag
    test_commit = f"release:{git_fingerprint(WORKSPACE_ROOT)}|r2fu:{git_fingerprint(r2fu_root)}"
    expected_commit = args.expected_test_source_commit or test_commit

    if args.check_only:
        problems = verify_ledger(
            ledger=ledger, matrix_items=selected, expected_digests_by_zip=expected_digests,
            release_tag=args.release_tag, expected_test_source_commit=expected_commit,
        )
        if problems:
            print(f"CHECK_ONLY_FAIL ({len(problems)} problem(s)):", file=sys.stderr)
            for p in problems:
                print(f"  - {p}", file=sys.stderr)
            return 1
        print(f"CHECK_ONLY_PASS ({len(selected)} item(s))")
        return 0

    if args.dry_run:
        print(f"Dry-run release verification plan: tag={args.release_tag} items={len(selected)} testSourceCommit={test_commit}")
        for item in selected:
            rel = str(item["zipRelativePath"]).replace("\\", "/")
            sha = expected_digests.get(rel, "MISSING_ZIP")
            editor = _select_editor(item, args)
            actual = detect_actual_unity_version(editor, allow_path_fallback=True) if editor is not None else "none"
            expected_unity = str(item["unityVersion"]) if item.get("unityVersion") is not None else None
            skip_note = f" SKIP({skips[str(item['id'])]})" if str(item["id"]) in skips else ""
            resume_note = (
                " RESUME_SKIP"
                if args.resume and sha != "MISSING_ZIP" and can_resume_item(
                    ledger, str(item["id"]), expected_zip_sha256=sha,
                    expected_test_source_commit=test_commit,
                    expected_item_def_sha256=item_definition_sha256(item),
                    expected_unity_version=expected_unity,
                )
                else ""
            )
            print(f"  - {item['id']} | {item['kind']} | {item['distro']} | {item['rmw']} | {item['backend']} | unity={actual} | sha={sha[:12]}{skip_note}{resume_note}")
        return 0

    any_failed = False
    for item in selected:
        item_id = str(item["id"])
        rel = str(item["zipRelativePath"]).replace("\\", "/")
        zip_path = artifact_root / pathlib.PurePosixPath(rel)
        zip_sha = expected_digests.get(rel, "")
        editor = _select_editor(item, args)
        actual_unity = detect_actual_unity_version(editor, allow_path_fallback=True) if editor is not None else None
        expected_unity = str(item["unityVersion"]) if item.get("unityVersion") is not None else None
        item_def_sha = item_definition_sha256(item)
        if item_id in skips:
            record_attempt(ledger, item_id, {
                "status": "SKIP", "skipReason": skips[item_id], "startedAt": now_iso(), "finishedAt": now_iso(),
                "command": [], "exitCode": 0, "logPath": None, "zipSha256": zip_sha or None,
                "itemDefinitionSha256": item_def_sha,
                "unityVersion": actual_unity, "expectedUnityVersion": expected_unity,
                "rmw": item["rmw"], "testSourceCommit": test_commit,
            })
            save_ledger(ledger_path, ledger)
            print(f"SKIP {item_id}: {skips[item_id]}", flush=True)
            continue
        if not zip_sha:
            record_attempt(ledger, item_id, {
                "status": "FAIL", "error": f"Missing artifact ZIP: {zip_path}", "startedAt": now_iso(), "finishedAt": now_iso(),
                "command": [], "exitCode": 2, "logPath": None, "zipSha256": None,
                "itemDefinitionSha256": item_def_sha,
                "unityVersion": actual_unity, "expectedUnityVersion": expected_unity,
                "rmw": item["rmw"], "testSourceCommit": test_commit,
            })
            save_ledger(ledger_path, ledger)
            any_failed = True
            print(f"FAIL {item_id}: missing ZIP {zip_path}", flush=True)
            continue
        if args.resume and can_resume_item(
            ledger, item_id, expected_zip_sha256=zip_sha,
            expected_test_source_commit=test_commit, expected_item_def_sha256=item_def_sha,
            expected_unity_version=expected_unity,
        ):
            print(f"RESUME_SKIP {item_id} (PASS matches zipSha256, testSourceCommit, itemDef & unityVersion)", flush=True)
            continue
        if not _run_one(item, args, zip_path, zip_sha, evidence_dir, ledger, test_commit):
            any_failed = True
        save_ledger(ledger_path, ledger)

    if args.no_check_after and only_ids:
        return 1 if any_failed else 0
    problems = verify_ledger(
        ledger=ledger, matrix_items=matrix_items, expected_digests_by_zip=expected_digests,
        release_tag=args.release_tag, expected_test_source_commit=expected_commit,
    )
    if problems:
        print(f"VERIFICATION_INCOMPLETE ({len(problems)} problem(s)):", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    return 1 if any_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
