#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Non-Unity release verification handlers reusing existing package/validate/release helpers."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import zipfile

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
for _sub in (SCRIPTS_ROOT, SCRIPTS_ROOT / "package", SCRIPTS_ROOT / "release", SCRIPTS_ROOT / "validate"):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

import _release_kit_validation as kit_val  # noqa: E402
import publish_r2fu_windows_release as pub  # noqa: E402
import validate_r2fu_native_plugin_inventory as inv  # noqa: E402
import verify_r2fu_windows_native_loads as load_gate  # noqa: E402
from _verification_ledger import sha256_file  # noqa: E402

OPENSSL_PAIRS = {
    "humble": ("libcrypto-1_1-x64.dll", "libssl-1_1-x64.dll"),
    "jazzy": ("libcrypto-3-x64.dll", "libssl-3-x64.dll"),
    "lyrical": ("libcrypto-3-x64.dll", "libssl-3-x64.dll"),
}
EXPECTED_ACTION_BASENAMES = tuple(
    f"{pkg}_action_{act}__rosidl_typesupport_{ts}_native"
    for pkg, act in (
        ("example_interfaces", "fibonacci"),
        ("test_msgs", "fibonacci"),
        ("test_msgs", "nested_message"),
        ("tf2_msgs", "lookup_transform"),
    )
    for ts in ("c", "fastrtps_c", "introspection_c")
)


def _write_log(log_path: pathlib.Path, lines: list[str]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _extract_dll_zip_inventory(zip_path: pathlib.Path, prefix: str) -> set[str]:
    with zipfile.ZipFile(zip_path) as zf:
        return {n for n in zf.namelist() if n.startswith(prefix) and n.lower().endswith(".dll")}


def _run_openssl_check(distro: str, zip_path: pathlib.Path, ros2_root: pathlib.Path, log_path: pathlib.Path) -> dict[str, object]:
    pair = OPENSSL_PAIRS[distro]
    with zipfile.ZipFile(zip_path) as zf:
        packaged = {name: hashlib_sha256(zf.read(f"Ros2ForUnity/Plugins/Windows/x86_64/{name}")) for name in pair}
    candidates = [ros2_root / "bin", ros2_root / ".pixi" / "envs" / "default" / "Library" / "bin"]
    matched = None
    for cdir in candidates:
        if all((cdir / name).is_file() for name in pair):
            if all(sha256_file(cdir / name) == packaged[name] for name in pair):
                matched = str(cdir)
                break
    if matched is None:
        raise RuntimeError(f"{distro}: OpenSSL pair {pair} did not match any ROS bin dir in {candidates}")
    _write_log(log_path, [f"distro={distro}", f"pair={list(pair)}", f"matchedRosDir={matched}", f"sha256={packaged}"])
    return {"pair": list(pair), "matchedRosDir": matched, "sha256": packaged}


def hashlib_sha256(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _load_linux_allowlist(cfg: dict[str, object], field: str, distro: str) -> set[str]:
    mapping = cfg.get(field, {})
    if not isinstance(mapping, dict):
        raise RuntimeError(f"Baseline config field '{field}' must be an object.")
    entries = mapping.get(distro, [])
    if not isinstance(entries, list) or not all(isinstance(x, str) and x for x in entries):
        raise RuntimeError(f"Baseline config field '{field}.{distro}' must be a list of non-empty strings.")
    return set(entries)


def _run_inventory_diff(
    item: dict[str, object],
    *,
    artifact_root: pathlib.Path,
    zip_path: pathlib.Path,
    baseline_config: pathlib.Path,
    previous_linux_zip: pathlib.Path | None,
    previous_linux_zip_sha256: str | None,
    log_path: pathlib.Path,
) -> dict[str, object]:
    distro = str(item["distro"])
    platform = str(item["platform"])
    if not baseline_config.is_file():
        raise RuntimeError(f"Baseline config missing: '{baseline_config}'.")
    cfg = json.loads(baseline_config.read_text(encoding="utf-8-sig"))
    if platform == "windows_x86_64":
        baseline_zip = SCRIPTS_ROOT.parent / cfg["localDir"] / distro / platform / zip_path.name
        if not baseline_zip.is_file():
            raise RuntimeError(
                f"Baseline ZIP missing for {distro}: '{baseline_zip}'. Restore via fetch_r2fu_inventory_baseline.py."
            )
        expected_sha = str(cfg.get("sha256", {}).get(distro) or "").lower()
        if len(expected_sha) != 64:
            raise RuntimeError(f"Baseline config '{baseline_config}' is missing a valid SHA-256 for '{distro}'.")
        prefix = "Ros2ForUnity/Plugins/Windows/x86_64/"
        with tempfile.TemporaryDirectory(prefix="r2fu-inv-actual-") as tmp:
            asset_dir = pathlib.Path(tmp) / "Ros2ForUnity"
            for rel_name in _extract_dll_zip_inventory(zip_path, prefix):
                target = asset_dir / pathlib.PurePosixPath(rel_name[len("Ros2ForUnity/"):])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"")
            report = inv.validate_inventory(
                asset_dir=asset_dir,
                expected_zip=baseline_zip,
                expected_sha256=expected_sha,
                ros_distro=distro,
                expected_removed=inv.load_expected_removed(baseline_config, distro),
                expected_added=inv.load_expected_added(baseline_config, distro),
            )
        _write_log(log_path, [json.dumps(report, indent=2)])
        return report

    if previous_linux_zip is None or not previous_linux_zip.is_file():
        raise RuntimeError(
            "Linux inventory diff requires --previous-linux-zip pointing to the prior trusted Linux ZIP."
        )
    if not previous_linux_zip_sha256 or len(previous_linux_zip_sha256.strip()) != 64:
        raise RuntimeError(
            "Linux inventory diff requires --previous-linux-zip-sha256 with the trusted 64-hex SHA-256 digest."
        )
    expected_linux_sha = previous_linux_zip_sha256.strip().lower()
    with tempfile.TemporaryDirectory(prefix="r2fu-inv-linux-") as tmp:
        snapshot = pathlib.Path(tmp) / "prev-linux.zip"
        snapshot.write_bytes(previous_linux_zip.read_bytes())
        actual_linux_sha = sha256_file(snapshot)
        if actual_linux_sha != expected_linux_sha:
            raise RuntimeError(
                f"Previous Linux ZIP SHA-256 mismatch: expected {expected_linux_sha}, got {actual_linux_sha}."
            )
        with zipfile.ZipFile(snapshot) as zf:
            prev_names = set(zf.namelist())
    with zipfile.ZipFile(zip_path) as zf:
        cur_names = set(zf.namelist())
    cur_so = {n for n in cur_names if n.startswith("Ros2ForUnity/Plugins/Linux/x86_64/") and (".so." in n or n.endswith(".so"))}
    prev_so = {n for n in prev_names if n.startswith("Ros2ForUnity/Plugins/Linux/x86_64/") and (".so." in n or n.endswith(".so"))}
    allowed_added = _load_linux_allowlist(cfg, "linuxExpectedAdded", distro)
    allowed_removed = _load_linux_allowlist(cfg, "linuxExpectedRemoved", distro)
    overlap = sorted(allowed_added & allowed_removed)
    if overlap:
        raise RuntimeError(f"Baseline config lists Linux paths in both allowlists: {overlap}")
    stale_removed = sorted(allowed_removed - prev_so)
    stale_added = sorted(allowed_added & prev_so)
    if stale_removed or stale_added:
        raise RuntimeError(
            f"Baseline config has stale Linux allowlist entries: removed={stale_removed}, added={stale_added}"
        )
    added = sorted(cur_so - prev_so)
    removed = sorted(prev_so - cur_so)
    unexpected_added = sorted(set(added) - allowed_added)
    unexpected_removed = sorted(set(removed) - allowed_removed)
    report = {
        "previousLinuxZip": str(previous_linux_zip),
        "previousLinuxZipSha256": actual_linux_sha,
        "baselineCount": len(prev_so),
        "count": len(cur_so),
        "added": added,
        "removed": removed,
        "expectedAdded": sorted(allowed_added),
        "expectedRemoved": sorted(allowed_removed),
        "unexpectedAdded": unexpected_added,
        "unexpectedRemoved": unexpected_removed,
    }
    _write_log(log_path, [json.dumps(report, indent=2)])
    if unexpected_added or unexpected_removed:
        raise RuntimeError(
            f"Unexpected Linux native inventory delta: added={unexpected_added}, removed={unexpected_removed}"
        )
    return report


def _run_linux_closure_rpath(
    *, zip_path: pathlib.Path, r2fu_root: pathlib.Path, wsl2_distro: str, log_path: pathlib.Path
) -> dict[str, object]:
    check_script = r2fu_root / "docker" / "check_native_closure.sh"
    if not check_script.is_file():
        raise RuntimeError(f"Missing R2FU closure script: '{check_script}'")
    py_script = (
        "import json, pathlib, subprocess, sys, tempfile, zipfile\n"
        "zp, cs = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
        "with tempfile.TemporaryDirectory(prefix='r2fu-closure-') as td:\n"
        "    root = pathlib.Path(td)\n"
        "    with zipfile.ZipFile(zp) as zf: zf.extractall(root)\n"
        "    pdir = root / 'Ros2ForUnity' / 'Plugins' / 'Linux' / 'x86_64'\n"
        "    proc = subprocess.run(['bash', str(cs), str(pdir), str(root), str(root / 'ldd.log')], capture_output=True, text=True)\n"
        "    print(proc.stdout)\n"
        "    if proc.stderr: print(proc.stderr, file=sys.stderr)\n"
        "    if proc.returncode != 0: sys.exit(proc.returncode)\n"
        "    sos = sorted(p for p in pdir.rglob('*') if p.is_file() and ('.so.' in p.name or p.name.endswith('.so')))\n"
        "    bad = []\n"
        "    for so in sos:\n"
        "        rd = subprocess.run(['readelf', '-d', str(so)], capture_output=True, text=True, check=True)\n"
        "        for line in rd.stdout.splitlines():\n"
        "            if '(RPATH)' in line or '(RUNPATH)' in line:\n"
        "                s, e = line.find('['), line.rfind(']')\n"
        "                if s >= 0 and e > s:\n"
        "                    parts = line[s+1:e].split(':')\n"
        "                    if '.' in parts or '' in parts: bad.append((str(so), line.strip()))\n"
        "    print(json.dumps({'elfCount': len(sos), 'badRpath': bad}))\n"
        "    if bad: sys.exit(2)\n"
    )
    win_zip_wsl = subprocess.check_output(["wsl.exe", "-d", wsl2_distro, "-e", "wslpath", "-a", "-u", str(zip_path)], text=True).strip()
    win_cs_wsl = subprocess.check_output(["wsl.exe", "-d", wsl2_distro, "-e", "wslpath", "-a", "-u", str(check_script)], text=True).strip()
    proc = subprocess.run(
        ["wsl.exe", "-d", wsl2_distro, "-e", "python3", "-c", py_script, win_zip_wsl, win_cs_wsl],
        capture_output=True,
        text=True,
        check=False,
    )
    _write_log(log_path, [proc.stdout, proc.stderr, f"exitCode={proc.returncode}"])
    if proc.returncode != 0:
        raise RuntimeError(f"Linux closure/RPATH check failed ({proc.returncode}); see {log_path}")
    return {"wsl2Distro": wsl2_distro, "exitCode": proc.returncode}


def run_non_unity_check(
    item: dict[str, object],
    *,
    release_tag: str,
    artifact_root: pathlib.Path,
    zip_path: pathlib.Path | None = None,
    r2fu_root: pathlib.Path,
    ros2_windows_root: pathlib.Path,
    baseline_config: pathlib.Path,
    previous_linux_zip: pathlib.Path | None,
    previous_linux_zip_sha256: str | None = None,
    wsl2_distro: str,
    log_path: pathlib.Path,
) -> dict[str, object]:
    kind = str(item["kind"])
    distro = str(item["distro"])
    platform = str(item["platform"])
    target_zip = zip_path or (artifact_root / pathlib.PurePosixPath(str(item["zipRelativePath"])))
    if kind == "archive_metadata":
        art = pub.validate_release_artifact(artifact_root, distro, release_tag, platform=platform)
        _write_log(log_path, [f"zip={art.zip_path}", f"sha256={art.sha256}", f"ros2cs={art.ros2cs_sha}", f"r2fu={art.ros2_for_unity_sha}"])
        return {"sha256": art.sha256, "ros2csSha": art.ros2cs_sha, "r2fuSha": art.ros2_for_unity_sha}
    if kind == "inventory_diff":
        return _run_inventory_diff(
            item,
            artifact_root=artifact_root,
            zip_path=target_zip,
            baseline_config=baseline_config,
            previous_linux_zip=previous_linux_zip,
            previous_linux_zip_sha256=previous_linux_zip_sha256,
            log_path=log_path,
        )
    if kind == "openssl":
        ros2_root = ros2_windows_root / f"ros2_{distro}"
        return _run_openssl_check(distro, target_zip, ros2_root, log_path)
    if kind == "native_load":
        res = load_gate.verify_native_dll_loads(target_zip)
        _write_log(log_path, [json.dumps(res, indent=2)])
        return res
    if kind == "kit_gate":
        art = pub.validate_release_artifact(artifact_root, distro, release_tag, platform=platform)
        kit = kit_val.validate_kit_artifact(artifact_root, art, release_tag, platform=platform)
        _write_log(log_path, [f"kit={kit.zip_path}", f"sha256={kit.sha256}", f"runtimeSha256={art.sha256}"])
        return {"kitSha256": kit.sha256, "runtimeSha256": art.sha256}
    if kind == "linux_closure_rpath":
        return _run_linux_closure_rpath(zip_path=target_zip, r2fu_root=r2fu_root, wsl2_distro=wsl2_distro, log_path=log_path)
    raise ValueError(f"Unsupported non-Unity check kind: {kind}")
