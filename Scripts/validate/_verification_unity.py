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
import threading
import time
import zipfile

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT / "validate") not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT / "validate"))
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
FOREIGN_PROC_NAMES = ("Runner.Worker.exe", "Unity.exe", "cl.exe", "ninja.exe", "cmake.exe", "rmw_zenohd.exe")
ENV_SCRIPT_NAMES = {
    "humble": "Enter-Ros2HumbleEnv.py",
    "jazzy": "Enter-Ros2JazzyEnv.py",
    "lyrical": "Enter-Ros2LyricalEnv.py",
}


def list_active_processes(names: tuple[str, ...] = FOREIGN_PROC_NAMES) -> list[tuple[str, str]]:
    """Return active (imageName, pid) pairs on Windows matching any name in `names`."""
    if os.name != "nt":
        return []
    proc = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    )
    matches: list[tuple[str, str]] = []
    wanted = set(names)
    for line in proc.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0] in wanted:
            matches.append((parts[0], parts[1]))
    return matches


def wait_for_idle_toolchain(poll_seconds: float = 5.0, max_wait_seconds: float = 600.0) -> None:
    """Wait until no external CI runner, Unity, compiler, or Zenoh processes are active; never kill them."""
    if os.name != "nt":
        return
    deadline = time.monotonic() + max_wait_seconds
    while True:
        active = list_active_processes()
        if not active:
            return
        names = sorted({name for name, _ in active})
        if time.monotonic() > deadline:
            raise RuntimeError(f"Timed out waiting for active processes to finish: {names}")
        print(f"Waiting for active process(es): {names}", flush=True)
        time.sleep(poll_seconds)


class RunnerOverlapWatcher:
    """Polls for GitHub Actions Runner.Worker.exe starting mid-attempt without disturbing it."""

    def __init__(self, interval_seconds: float = 2.0) -> None:
        self._interval = interval_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.seen_pids: set[str] = set()

    def _poll(self) -> None:
        while not self._stop.is_set():
            for name, pid in list_active_processes(("Runner.Worker.exe",)):
                if pid not in self.seen_pids:
                    self.seen_pids.add(pid)
                    print(f"WARNING: detected concurrent {name} (PID {pid}) during attempt", flush=True)
            self._stop.wait(self._interval)

    def __enter__(self) -> "RunnerOverlapWatcher":
        if os.name == "nt":
            self._thread = threading.Thread(target=self._poll, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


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
) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    with log_path.open("w", encoding="utf-8") as lf:
        lf.write(f"cwd={cwd}\ncmd={cmd}\n")
        if env:
            lf.write(f"extraEnv={env}\n")
        lf.write("\n")
        lf.flush()
        proc = subprocess.run(cmd, cwd=str(cwd), env=full_env, stdout=lf, stderr=subprocess.STDOUT, text=True, check=False)
        lf.write(f"\nexitCode={proc.returncode}\n")
    return proc.returncode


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
    ti_path = host_dir / "test-input.json"
    stamp_path = host_dir / ".rv-host-stamp.json"
    if ti_path.is_file() and stamp_path.is_file():
        stamp = json.loads(stamp_path.read_text(encoding="utf-8-sig"))
        if (
            str(stamp.get("zipSha256", "")).lower() == zip_sha256.lower()
            and str(stamp.get("testSourceCommit", "")) == test_source_commit
        ):
            return json.loads(ti_path.read_text(encoding="utf-8-sig"))
    wait_for_idle_toolchain()
    _copy_clean_host_template(host_template, host_dir)
    cmd = [
        "cmd.exe", "/d", "/c", str(host_dir / "run_host.cmd"),
        str(host_dir / "prepare_host.ps1"), "-ReleaseZip", str(zip_path),
    ]
    rc = run_cmd(cmd, log_path, cwd=host_dir)
    if rc != 0:
        raise RuntimeError(f"UnityTestHost prepare failed ({rc}); see {log_path}")
    stamp_path.write_text(
        json.dumps({"zipSha256": zip_sha256.lower(), "testSourceCommit": test_source_commit}, indent=2) + "\n",
        encoding="utf-8",
    )
    return json.loads(ti_path.read_text(encoding="utf-8-sig"))


def run_player_smoke(
    item: dict[str, object],
    *,
    zip_path: pathlib.Path,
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
    distro = str(item["distro"])
    rmw = str(item["rmw"])
    backend = str(item["backend"])
    target = "linux" if item["platform"] == "ubuntu_wsl2_x86_64" else "windows"
    smoke_script = SCRIPTS_ROOT / "smoke" / "smoke_r2fu_windows_player.py"
    item_scratch = scratch_root / "s" / str(item["id"]) / f"a{attempt_num}"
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
    extra_env: dict[str, str] = {}
    meta: dict[str, object] = {}
    if target == "linux":
        cmd.extend(["--wsl2-distro", wsl2_distro])
    if rmw == "rmw_zenoh_cpp":
        router_exe = ros2_windows_root / f"ros2_{distro}" / "Lib" / "rmw_zenoh_cpp" / "rmw_zenohd.exe"
        cmd.extend(["--zenoh-router", str(router_exe)])
        extra_env, port_mode = prepare_zenoh_port_override(zip_path, scratch_root / "zcfg", zenoh_port)
        meta["zenohPort"] = port_mode

    attempt_dir.mkdir(parents=True, exist_ok=True)
    rc = run_cmd(cmd, attempt_log, cwd=SCRIPTS_ROOT.parent, env=extra_env or None)
    summary_file = next(item_scratch.rglob("validation-summary.json"), None) if item_scratch.exists() else None
    if summary_file and summary_file.is_file():
        sdata = json.loads(summary_file.read_text(encoding="utf-8-sig"))
        shutil.copy2(summary_file, attempt_dir / "validation-summary.json")
        meta["verdict"] = sdata.get("verdict")
        meta["markers"] = sdata.get("markers")
        meta["nativeLoadErrors"] = len(sdata.get("nativeLoadErrors", []))
        for k in ("unityPlayerBuild", "unityPlayerRun", "ros2TopicEcho", "zenohRouter"):
            lp = sdata.get("logs", {}).get(k)
            if lp and pathlib.Path(lp).is_file():
                shutil.copy2(lp, attempt_dir / pathlib.Path(lp).name)
        player_log = sdata.get("logs", {}).get("unityPlayerRun")
        if player_log and pathlib.Path(player_log).is_file():
            ptxt = pathlib.Path(player_log).read_text(encoding="utf-8", errors="ignore")
            meta["hasExpectedRmw"] = f"RMW: {rmw}" in ptxt
            meta["hasStreamingAssetsSource"] = "(source: StreamingAssets)" in ptxt
            if rmw == "rmw_cyclonedds_cpp" and (not meta["hasExpectedRmw"] or not meta["hasStreamingAssetsSource"]):
                meta["error"] = (
                    f"Cyclone Player log check failed: hasExpectedRmw={meta['hasExpectedRmw']} "
                    f"hasStreamingAssetsSource={meta['hasStreamingAssetsSource']}"
                )
                return (rc if rc != 0 else 2), cmd, meta
            if target == "linux":
                for needle in ("UnsatisfiedLinkError", "DllNotFoundException"):
                    if needle in ptxt:
                        meta["error"] = f"Forbidden Linux error found in player log: {needle}"
                        return (rc if rc != 0 else 3), cmd, meta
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
    distro = str(item["distro"])
    kind = str(item["kind"])
    host_template = r2fu_root / "tests" / "UnityTestHost"
    host_dir = scratch_root / "h" / distro
    attempt_dir.mkdir(parents=True, exist_ok=True)
    ti = ensure_prepared_host(
        host_template=host_template, host_dir=host_dir, zip_path=zip_path,
        zip_sha256=zip_sha256, test_source_commit=test_source_commit, log_path=attempt_dir / "prepare.log",
    )
    wait_for_idle_toolchain()
    if kind in ("unity_host_editmode", "unity_host_playmode"):
        mode = "EditMode" if kind.endswith("editmode") else "PlayMode"
        xml_path = attempt_dir / f"{mode}.xml"
        cmd = [
            "cmd.exe", "/d", "/c", str(host_dir / "run_host.cmd"), str(host_dir / "run_tests.ps1"),
            "-TestPlatform", mode, "-UnityPath", str(unity_editor), "-Results", str(xml_path),
        ]
        rc = run_cmd(cmd, attempt_log, cwd=host_dir)
        meta: dict[str, object] = {"testInput": ti}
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
    rc = run_cmd(cmd, attempt_log, cwd=host_dir)
    archived = _archive_player_logs(out_dir, attempt_dir)
    return rc, cmd, {"runs": runs, "testInput": ti, "archivedPlayerLogs": archived}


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
    distro = str(item["distro"])
    host_template = r2fu_root / "tests" / "UnityTestHost"
    probe_dir = host_template / "Probes" / "DomainReload"
    host_dir = scratch_root / "h" / distro
    attempt_dir.mkdir(parents=True, exist_ok=True)
    ensure_prepared_host(
        host_template=host_template, host_dir=host_dir, zip_path=zip_path,
        zip_sha256=zip_sha256, test_source_commit=test_source_commit, log_path=attempt_dir / "prepare.log",
    )
    signal_dir = scratch_root / "sig" / distro
    if signal_dir.exists():
        shutil.rmtree(signal_dir)
    (signal_dir / "tmp").mkdir(parents=True, exist_ok=True)
    probe_dst = host_dir / "Assets" / "Tests" / "EditMode" / "B6CrossProcessReloadProbe.cs"
    probe_meta = probe_dst.with_suffix(".cs.meta")
    shutil.copy2(probe_dir / "B6CrossProcessReloadProbe.cs", probe_dst)

    obs_json = attempt_dir / "observer.json"
    obs_log = attempt_dir / "observer.log"
    enter_env = SCRIPTS_ROOT / "env" / ENV_SCRIPT_NAMES[distro]
    obs_cmd = [
        sys.executable, "-B", str(enter_env), "--temp-root", str(signal_dir / "tmp"), "--quiet", "--",
        "python", str(probe_dir / "handshake_observer.py"),
        "/r2fu_reload_graph_topic", str(signal_dir), str(obs_json),
    ]
    wait_for_idle_toolchain()
    unity_cmd = [
        str(unity_editor), "-batchmode", "-nographics", "-projectPath", str(host_dir),
        "-runTests", "-testPlatform", "EditMode",
        "-testFilter", "B6CrossProcessReloadProbe.ReloadWithLiveContextIsCleanAcrossProcesses",
        "-testResults", str(attempt_dir / "EditMode-F12.xml"),
        "-logFile", str(attempt_dir / "EditMode-F12.log"),
    ]
    with obs_log.open("w", encoding="utf-8") as olf:
        obs = subprocess.Popen(obs_cmd, stdout=olf, stderr=subprocess.STDOUT, text=True)
        try:
            deadline = time.monotonic() + 120
            while not (signal_dir / "observer_ready").exists():
                if obs.poll() is not None:
                    return 1, unity_cmd, {"error": f"F-12 observer exited early ({obs.returncode})"}
                if time.monotonic() > deadline:
                    return 1, unity_cmd, {"error": "F-12 observer ready timeout"}
                time.sleep(0.2)
            rc = run_cmd(unity_cmd, attempt_log, cwd=host_dir, env={"R2FU_F12_SIGNAL_DIR": str(signal_dir)})
            (signal_dir / "done").write_text("done", encoding="utf-8")
            obs_rc = obs.wait(timeout=60)
            obs_data = json.loads(obs_json.read_text(encoding="utf-8")) if obs_json.is_file() else {}
            xml_path = attempt_dir / "EditMode-F12.xml"
            counts = parse_nunit_xml_counts(xml_path) if xml_path.is_file() else {}
            meta = {"observerExit": obs_rc, "observer": obs_data, "counts": counts}
            if rc != 0 or obs_rc != 0 or obs_data.get("stage") != "finished" or obs_data.get("maxPublishersAfterReload") != 1:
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
                    obs.kill()
            for leftover in (probe_dst, probe_meta):
                if leftover.exists():
                    leftover.unlink()
