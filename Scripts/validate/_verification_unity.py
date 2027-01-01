#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""UnityTestHost, F-12 domain-reload, Player smoke, and CI/toolchain overlap helpers."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import time
import uuid
import zipfile

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT / "validate") not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT / "validate"))
from _verification_env import (  # noqa: E402
    FOREIGN_PROC_NAMES,
    RunnerOverlapWatcher,
    apply_env_overrides,
    detect_actual_unity_version,
    list_active_processes,
    popen_session_kwargs,
    rmw_env_override,
    terminate_process_tree,
    verify_reported_zip_sha256,
    verify_rmw_in_log_text,
    wait_for_idle_toolchain,
)
from _verification_ledger import parse_nunit_xml_counts  # noqa: E402

HOST_IGNORE_NAMES = {
    "Library",
    "Logs",
    "Temp",
    "Build",
    "UserSettings",
    ".asset-extract",
    "Probes",
    "test-input.json",
}
ENV_SCRIPT_NAMES = {
    "humble": "Enter-Ros2HumbleEnv.py",
    "jazzy": "Enter-Ros2JazzyEnv.py",
    "lyrical": "Enter-Ros2LyricalEnv.py",
}


def _port_is_bindable(port: int) -> bool:
    for family, host in ((socket.AF_INET6, "::"), (socket.AF_INET, "127.0.0.1")):
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            sock.bind((host, port))
        except OSError:
            return False
        finally:
            sock.close()
    return True


def prepare_zenoh_port_override(
    zip_path: pathlib.Path, work_dir: pathlib.Path, requested_port: int | None
) -> tuple[dict[str, str], str]:
    """Use default port 7447 when bindable; otherwise patch temporary JSON5 configs to a free port."""
    if requested_port is None and _port_is_bindable(7447):
        return {}, "default:7447"
    target_port = requested_port if requested_port is not None else 17447
    if not _port_is_bindable(target_port):
        for candidate in range(17448, 17550):
            if _port_is_bindable(candidate):
                target_port = candidate
                break
        else:
            raise RuntimeError("No bindable loopback port found for Zenoh router.")
    cfg_dir = work_dir / f"zenoh-port-{target_port}"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    router_cfg = cfg_dir / f"router_{target_port}.json5"
    session_cfg = cfg_dir / f"session_{target_port}.json5"
    prefix = "StreamingAssets/Ros2ForUnity/share/rmw_zenoh_cpp/config/"
    with zipfile.ZipFile(zip_path) as zf:
        r_txt = zf.read(prefix + "DEFAULT_RMW_ZENOH_ROUTER_CONFIG.json5").decode("utf-8")
        s_txt = zf.read(prefix + "DEFAULT_RMW_ZENOH_SESSION_CONFIG.json5").decode("utf-8")
    r_new = r_txt.replace('"tcp/[::]:7447"', f'"tcp/[::]:{target_port}"')
    s_new = s_txt.replace('"tcp/localhost:7447"', f'"tcp/localhost:{target_port}"')
    if r_new == r_txt or s_new == s_txt:
        raise RuntimeError(f"Failed to patch Zenoh port 7447 -> {target_port} in {zip_path.name}")
    router_cfg.write_text(r_new, encoding="utf-8")
    session_cfg.write_text(s_new, encoding="utf-8")
    return (
        {"ZENOH_ROUTER_CONFIG_URI": str(router_cfg), "ZENOH_SESSION_CONFIG_URI": str(session_cfg)},
        f"override:{target_port}",
    )


def _copy_clean_host_template(host_template: pathlib.Path, dst: pathlib.Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)

    def _ignore(directory: str, names: list[str]) -> set[str]:
        rel = pathlib.Path(directory).relative_to(host_template)
        ignored = set()
        for name in names:
            if name in HOST_IGNORE_NAMES and rel == pathlib.Path("."):
                ignored.add(name)
            elif rel == pathlib.Path(".") and (
                name.endswith(".log") or name.startswith("test-results-")
            ):
                ignored.add(name)
            elif rel == pathlib.Path("Assets") and name in ("Ros2ForUnity", "Ros2ForUnity.meta"):
                ignored.add(name)
        return ignored

    shutil.copytree(host_template, dst, ignore=_ignore)


def run_cmd(
    cmd: list[str],
    log_path: pathlib.Path,
    *,
    cwd: pathlib.Path,
    env: dict[str, str] | None = None,
    unset_env: tuple[str, ...] = (),
    timeout_seconds: float | None = None,
) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    full_env = apply_env_overrides(os.environ, env, unset_env)
    popen_kwargs = popen_session_kwargs()
    with log_path.open("w", encoding="utf-8") as lf:
        lf.write(f"cwd={cwd}\ncmd={cmd}\n")
        if env:
            lf.write(f"extraEnv={env}\n")
        if unset_env:
            lf.write(f"unsetEnv={list(unset_env)}\n")
        if timeout_seconds is not None:
            lf.write(f"timeoutSeconds={timeout_seconds}\n")
        lf.write("\n")
        lf.flush()
        proc = subprocess.Popen(cmd, cwd=str(cwd), env=full_env, stdout=lf, stderr=subprocess.STDOUT, text=True, **popen_kwargs)
        try:
            rc = proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            terminate_process_tree(proc)
            lf.write(f"\nTIMEOUT after {timeout_seconds}s; terminated spawned process tree (pid={proc.pid}).\nexitCode=124\n")
            return 124
        lf.write(f"\nexitCode={rc}\n")
    return rc


def ensure_prepared_host(
    *,
    host_template: pathlib.Path,
    host_dir: pathlib.Path,
    zip_path: pathlib.Path,
    zip_sha256: str,
    test_source_commit: str,
    log_path: pathlib.Path,
) -> dict[str, object]:
    """Prepare a disposable UnityTestHost without -SourceCheckout unless ZIP and test source match."""
    host_template = host_template.resolve()
    host_dir = host_dir.resolve()
    zip_path = zip_path.resolve()
    log_path = log_path.resolve()
    ti_path = host_dir / "test-input.json"
    stamp_path = host_dir / ".rv-host-stamp.json"
    if ti_path.is_file() and stamp_path.is_file():
        stamp = json.loads(stamp_path.read_text(encoding="utf-8-sig"))
        ti = json.loads(ti_path.read_text(encoding="utf-8-sig"))
        if (
            str(stamp.get("zipSha256", "")).lower() == zip_sha256.lower()
            and str(stamp.get("testSourceCommit", "")) == test_source_commit
            and verify_reported_zip_sha256(ti.get("zipSha256"), zip_sha256, label="UnityTestHost cache") is None
        ):
            return ti
    wait_for_idle_toolchain()
    _copy_clean_host_template(host_template, host_dir)
    cmd = [
        "cmd.exe", "/d", "/c", str(host_dir / "run_host.cmd"),
        str(host_dir / "prepare_host.ps1"), "-ReleaseZip", str(zip_path),
    ]
    rc = run_cmd(cmd, log_path, cwd=host_dir, timeout_seconds=600)
    if rc != 0:
        raise RuntimeError(f"UnityTestHost prepare failed ({rc}); see {log_path}")
    ti = json.loads(ti_path.read_text(encoding="utf-8-sig"))
    sha_err = verify_reported_zip_sha256(ti.get("zipSha256"), zip_sha256, label="UnityTestHost test-input.json")
    if sha_err:
        raise RuntimeError(sha_err)
    stamp_path.write_text(
        json.dumps({"zipSha256": zip_sha256.lower(), "testSourceCommit": test_source_commit}, indent=2) + "\n",
        encoding="utf-8",
    )
    return ti


def run_player_smoke(
    item: dict[str, object],
    *,
    zip_path: pathlib.Path,
    zip_sha256: str,
    unity_editor: pathlib.Path,
    scratch_root: pathlib.Path,
    attempt_dir: pathlib.Path,
    attempt_num: int,
    attempt_log: pathlib.Path,
    ros2_windows_root: pathlib.Path,
    wsl2_distro: str,
    zenoh_port: int | None,
) -> tuple[int, list[str], dict[str, object]]:
    wait_for_idle_toolchain()
    zip_path, unity_editor = zip_path.resolve(), unity_editor.resolve()
    scratch_root, attempt_dir, attempt_log = scratch_root.resolve(), attempt_dir.resolve(), attempt_log.resolve()
    ros2_windows_root = ros2_windows_root.resolve()
    distro = str(item["distro"])
    rmw = str(item["rmw"])
    backend = str(item["backend"])
    target = "linux" if item["platform"] == "ubuntu_wsl2_x86_64" else "windows"
    smoke_script = SCRIPTS_ROOT / "smoke" / "smoke_r2fu_windows_player.py"
    item_scratch = scratch_root / "s" / str(item["id"]) / f"a{attempt_num}-{uuid.uuid4().hex[:8]}"
    if item_scratch.exists():
        shutil.rmtree(item_scratch)
    cmd = [
        sys.executable, "-B", "-u", "-X", "utf8", str(smoke_script),
        "--ros-distro", distro,
        "--artifact-zip", str(zip_path),
        "--unity-editor", str(unity_editor),
        "--target", target,
        "--scratch-root", str(item_scratch),
        "--scripting-backend", backend,
        "--rmw-implementation", rmw,
    ]
    extra_env, unset_env = rmw_env_override(rmw)
    meta: dict[str, object] = {}
    if target == "linux":
        cmd.extend(["--wsl2-distro", wsl2_distro])
    if rmw == "rmw_zenoh_cpp":
        router_exe = ros2_windows_root / f"ros2_{distro}" / "Lib" / "rmw_zenoh_cpp" / "rmw_zenohd.exe"
        cmd.extend(["--zenoh-router", str(router_exe)])
        z_env, port_mode = prepare_zenoh_port_override(zip_path, scratch_root / "zcfg", zenoh_port)
        extra_env.update(z_env)
        meta["zenohPort"] = port_mode

    attempt_dir.mkdir(parents=True, exist_ok=True)
    rc = run_cmd(cmd, attempt_log, cwd=SCRIPTS_ROOT.parent, env=extra_env, unset_env=unset_env, timeout_seconds=2400)
    summaries = sorted(item_scratch.rglob("validation-summary.json")) if item_scratch.exists() else []
    if len(summaries) > 1:
        meta["error"] = f"Ambiguous player_smoke summaries found under '{item_scratch}': {[str(p) for p in summaries]}"
        return (rc if rc != 0 else 4), cmd, meta
    summary_file = summaries[0] if summaries else None
    if summary_file and summary_file.is_file():
        sdata = json.loads(summary_file.read_text(encoding="utf-8-sig"))
        shutil.copy2(summary_file, attempt_dir / "validation-summary.json")
        meta["verdict"] = sdata.get("verdict")
        meta["markers"] = sdata.get("markers")
        meta["reportedZipSha256"] = sdata.get("zipSha256")
        meta["nativeLoadErrors"] = len(sdata.get("nativeLoadErrors", []))
        for k in ("unityPlayerBuild", "unityPlayerRun", "ros2TopicEcho", "zenohRouter"):
            lp = sdata.get("logs", {}).get(k)
            if lp and pathlib.Path(lp).is_file():
                shutil.copy2(lp, attempt_dir / pathlib.Path(lp).name)
        sha_err = verify_reported_zip_sha256(sdata.get("zipSha256"), zip_sha256, label="player_smoke summary")
        if sha_err:
            meta["error"] = sha_err
            return (rc if rc != 0 else 4), cmd, meta
        player_log = sdata.get("logs", {}).get("unityPlayerRun")
        if player_log and pathlib.Path(player_log).is_file():
            ptxt = pathlib.Path(player_log).read_text(encoding="utf-8", errors="ignore")
            rmw_ok, observed_rmw, rmw_err = verify_rmw_in_log_text(ptxt, rmw, label="Player smoke log")
            meta["observedRmw"] = observed_rmw
            meta["hasExpectedRmw"] = rmw_ok
            meta["hasStreamingAssetsSource"] = "(source: StreamingAssets)" in ptxt
            if not rmw_ok:
                meta["error"] = rmw_err
                return (rc if rc != 0 else 2), cmd, meta
            if rmw == "rmw_cyclonedds_cpp" and not meta["hasStreamingAssetsSource"]:
                meta["error"] = "Cyclone Player log missing '(source: StreamingAssets)'."
                return (rc if rc != 0 else 2), cmd, meta
            if target == "linux":
                for needle in ("UnsatisfiedLinkError", "DllNotFoundException"):
                    if needle in ptxt:
                        meta["error"] = f"Forbidden Linux error found in player log: {needle}"
                        return (rc if rc != 0 else 3), cmd, meta
    elif rc == 0:
        meta["error"] = "player_smoke exited 0 without validation-summary.json."
        return 4, cmd, meta
    return rc, cmd, meta


def _archive_player_logs(out_dir: pathlib.Path, attempt_dir: pathlib.Path) -> list[str]:
    archived: list[str] = []
    if not out_dir.is_dir():
        return archived
    dst_root = attempt_dir / "player-artifacts"
    for path in sorted(out_dir.rglob("*")):
        if path.is_file() and path.suffix.lower() in (".log", ".json"):
            target = dst_root / path.relative_to(out_dir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            archived.append(str(target))
    return archived


def _verify_player_artifact_rmw(archived: list[str], expected_rmw: str) -> tuple[bool, list[str], str | None]:
    player_logs = [pathlib.Path(p) for p in archived if pathlib.Path(p).name.startswith("player-") and p.endswith(".log")]
    if not player_logs:
        return False, [], f"UnityTestHost Player: no player-*.log archived to verify 'RMW: {expected_rmw}'."
    observed: set[str] = set()
    for lp in player_logs:
        ok, seen, err = verify_rmw_in_log_text(lp.read_text(encoding="utf-8", errors="ignore"), expected_rmw, label=lp.name)
        observed.update(seen)
        if not ok:
            return False, sorted(observed), err
    return True, sorted(observed), None


def run_unity_host_item(
    item: dict[str, object],
    *,
    r2fu_root: pathlib.Path,
    zip_path: pathlib.Path,
    zip_sha256: str,
    test_source_commit: str,
    unity_editor: pathlib.Path,
    scratch_root: pathlib.Path,
    attempt_dir: pathlib.Path,
    attempt_num: int,
    attempt_log: pathlib.Path,
) -> tuple[int, list[str], dict[str, object]]:
    r2fu_root, zip_path, unity_editor = r2fu_root.resolve(), zip_path.resolve(), unity_editor.resolve()
    scratch_root, attempt_dir, attempt_log = scratch_root.resolve(), attempt_dir.resolve(), attempt_log.resolve()
    distro = str(item["distro"])
    kind = str(item["kind"])
    expected_rmw = str(item.get("rmw") or "rmw_fastrtps_cpp")
    rmw_env, unset_env = rmw_env_override(expected_rmw)
    host_template = r2fu_root / "tests" / "UnityTestHost"
    host_dir = scratch_root / "h" / distro
    attempt_dir.mkdir(parents=True, exist_ok=True)
    ti = ensure_prepared_host(
        host_template=host_template, host_dir=host_dir, zip_path=zip_path,
        zip_sha256=zip_sha256, test_source_commit=test_source_commit, log_path=attempt_dir / "prepare.log",
    )
    sha_err = verify_reported_zip_sha256(ti.get("zipSha256"), zip_sha256, label="UnityTestHost test-input.json")
    if sha_err:
        return 4, [], {"error": sha_err, "testInput": ti}
    wait_for_idle_toolchain()
    if kind in ("unity_host_editmode", "unity_host_playmode"):
        mode = "EditMode" if kind.endswith("editmode") else "PlayMode"
        xml_path = attempt_dir / f"{mode}.xml"
        cmd = [
            "cmd.exe", "/d", "/c", str(host_dir / "run_host.cmd"), str(host_dir / "run_tests.ps1"),
            "-TestPlatform", mode, "-UnityPath", str(unity_editor), "-Results", str(xml_path),
        ]
        rc = run_cmd(cmd, attempt_log, cwd=host_dir, env=rmw_env, unset_env=unset_env, timeout_seconds=1200)
        meta: dict[str, object] = {"testInput": ti}
        log_file = pathlib.Path(f"{xml_path}.log")
        if log_file.is_file():
            rmw_ok, seen, rmw_err = verify_rmw_in_log_text(log_file.read_text(encoding="utf-8", errors="ignore"), expected_rmw, label=log_file.name)
            meta["observedRmw"] = seen
            if not rmw_ok:
                meta["error"] = rmw_err
                return (rc if rc != 0 else 2), cmd, meta
        if xml_path.is_file():
            counts = parse_nunit_xml_counts(xml_path)
            meta["counts"] = counts
            if counts["failed"] != 0 or counts["skipped"] != 0 or counts["inconclusive"] != 0 or counts["passed"] <= 0:
                return (rc if rc != 0 else 1), cmd, meta
        return rc, cmd, meta

    backend = "Mono" if item["backend"] == "mono" else "IL2CPP"
    runs = int(item.get("runCount", 10))
    out_dir = scratch_root / "p" / distro / str(item["backend"]) / f"a{attempt_num}"
    out_exe = out_dir / "Probe.exe"
    cmd = [
        "cmd.exe", "/d", "/c", str(host_dir / "run_host.cmd"), str(host_dir / "build_player.ps1"),
        "-Target", "Windows", "-Backend", backend, "-UnityPath", str(unity_editor),
        "-Output", str(out_exe), "-Run", "-RunCount", str(runs),
    ]
    rc = run_cmd(cmd, attempt_log, cwd=host_dir, env=rmw_env, unset_env=unset_env, timeout_seconds=2400)
    archived = _archive_player_logs(out_dir, attempt_dir)
    meta = {"runs": runs, "testInput": ti, "archivedPlayerLogs": archived}
    rmw_ok, seen, rmw_err = _verify_player_artifact_rmw(archived, expected_rmw)
    meta["observedRmw"] = seen
    if not rmw_ok:
        meta["error"] = rmw_err
        return (rc if rc != 0 else 2), cmd, meta
    return rc, cmd, meta


def run_f12_item(
    item: dict[str, object],
    *,
    r2fu_root: pathlib.Path,
    zip_path: pathlib.Path,
    zip_sha256: str,
    test_source_commit: str,
    unity_editor: pathlib.Path,
    scratch_root: pathlib.Path,
    attempt_dir: pathlib.Path,
    attempt_log: pathlib.Path,
) -> tuple[int, list[str], dict[str, object]]:
    r2fu_root, zip_path, unity_editor = r2fu_root.resolve(), zip_path.resolve(), unity_editor.resolve()
    scratch_root, attempt_dir, attempt_log = scratch_root.resolve(), attempt_dir.resolve(), attempt_log.resolve()
    distro = str(item["distro"])
    expected_rmw = str(item.get("rmw") or "rmw_fastrtps_cpp")
    rmw_env, unset_env = rmw_env_override(expected_rmw)
    host_template = r2fu_root / "tests" / "UnityTestHost"
    probe_dir = host_template / "Probes" / "DomainReload"
    host_dir = scratch_root / "h" / distro
    attempt_dir.mkdir(parents=True, exist_ok=True)
    ti = ensure_prepared_host(
        host_template=host_template, host_dir=host_dir, zip_path=zip_path,
        zip_sha256=zip_sha256, test_source_commit=test_source_commit, log_path=attempt_dir / "prepare.log",
    )
    sha_err = verify_reported_zip_sha256(ti.get("zipSha256"), zip_sha256, label="F-12 test-input.json")
    if sha_err:
        return 4, [], {"error": sha_err, "testInput": ti}
    signal_dir = scratch_root / "sig" / distro
    if signal_dir.exists():
        shutil.rmtree(signal_dir)
    (signal_dir / "tmp").mkdir(parents=True, exist_ok=True)
    probe_dst = host_dir / "Assets" / "Tests" / "EditMode" / "B6CrossProcessReloadProbe.cs"
    probe_meta = probe_dst.with_suffix(".cs.meta")
    shutil.copy2(probe_dir / "B6CrossProcessReloadProbe.cs", probe_dst)

    obs_json, obs_log = attempt_dir / "observer.json", attempt_dir / "observer.log"
    enter_env = SCRIPTS_ROOT / "env" / ENV_SCRIPT_NAMES[distro]
    obs_cmd = [
        sys.executable, "-B", str(enter_env), "--temp-root", str(signal_dir / "tmp"), "--quiet", "--",
        "python", str(probe_dir / "handshake_observer.py"),
        "/r2fu_reload_graph_topic", str(signal_dir), str(obs_json),
    ]
    obs_env = apply_env_overrides(os.environ, rmw_env, unset_env)
    wait_for_idle_toolchain()
    f12_log = attempt_dir / "EditMode-F12.log"
    unity_cmd = [
        str(unity_editor), "-batchmode", "-nographics", "-projectPath", str(host_dir),
        "-runTests", "-testPlatform", "EditMode",
        "-testFilter", "B6CrossProcessReloadProbe.ReloadWithLiveContextIsCleanAcrossProcesses",
        "-testResults", str(attempt_dir / "EditMode-F12.xml"),
        "-logFile", str(f12_log),
    ]
    with obs_log.open("w", encoding="utf-8") as olf:
        obs = subprocess.Popen(obs_cmd, env=obs_env, stdout=olf, stderr=subprocess.STDOUT, text=True, **popen_session_kwargs())
        try:
            deadline = time.monotonic() + 120
            while not (signal_dir / "observer_ready").exists():
                if obs.poll() is not None:
                    return 1, unity_cmd, {"error": f"F-12 observer exited early ({obs.returncode})"}
                if time.monotonic() > deadline:
                    return 1, unity_cmd, {"error": "F-12 observer ready timeout"}
                time.sleep(0.2)
            rc = run_cmd(
                unity_cmd, attempt_log, cwd=host_dir,
                env={**rmw_env, "R2FU_F12_SIGNAL_DIR": str(signal_dir)}, unset_env=unset_env,
                timeout_seconds=900,
            )
            (signal_dir / "done").write_text("done", encoding="utf-8")
            obs_rc = obs.wait(timeout=60)
            obs_data = json.loads(obs_json.read_text(encoding="utf-8")) if obs_json.is_file() else {}
            xml_path = attempt_dir / "EditMode-F12.xml"
            counts = parse_nunit_xml_counts(xml_path) if xml_path.is_file() else {}
            meta: dict[str, object] = {"observerExit": obs_rc, "observer": obs_data, "counts": counts}
            if f12_log.is_file():
                rmw_ok, seen, rmw_err = verify_rmw_in_log_text(f12_log.read_text(encoding="utf-8", errors="ignore"), expected_rmw, label=f12_log.name)
                meta["observedRmw"] = seen
                if not rmw_ok:
                    meta["error"] = rmw_err
                    return (rc if rc != 0 else 2), unity_cmd, meta
            if rc != 0 or obs_rc != 0 or obs_data.get("stage") != "finished" or obs_data.get("maxPublishersAfterReload") != 1:
                return (rc if rc != 0 else 1), unity_cmd, meta
            pre_gids = set(obs_data.get("preGids") or [])
            post_gids = set(obs_data.get("postGids") or [])
            if (
                obs_data.get("staleGidSeenAfterReload") is not False
                or len(pre_gids) != 2
                or len(post_gids) != 1
                or bool(pre_gids & post_gids)
            ):
                meta["error"] = "F-12 endpoint GID verification failed (stale GID reappeared or missing GIDs)."
                return (rc if rc != 0 else 1), unity_cmd, meta
            if counts.get("passed") != 1 or counts.get("failed") != 0 or counts.get("skipped") != 0 or counts.get("inconclusive") != 0:
                return 1, unity_cmd, meta
            return 0, unity_cmd, meta
        finally:
            if obs.poll() is None:
                (signal_dir / "stop").write_text("stop", encoding="utf-8")
                try:
                    obs.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    terminate_process_tree(obs)
            for leftover in (probe_dst, probe_meta):
                if leftover.exists():
                    leftover.unlink()
