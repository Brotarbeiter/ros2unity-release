#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Shared fixture helpers for R2FU release publisher regression tests."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import sys
import uuid
import warnings
import zipfile

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT_PATH = SCRIPTS_ROOT / "release" / "publish_r2fu_windows_release.py"
PACKAGE_DIR = SCRIPTS_ROOT / "package"
if str(PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_DIR))
import package_r2fu_typesupport_kit as typesupport_kit  # noqa: E402

FIXTURE_MVID = uuid.UUID("12345678-1234-5678-9abc-def012345678")


def assembly_bytes(mvid: uuid.UUID = FIXTURE_MVID) -> bytes:
    """Return the smallest CLI metadata root with a #GUID stream."""
    version = b"v4.0.30319\0\0"
    streams = [(b"#Strings\0\0\0\0", b"\0" * 4), (b"#GUID\0\0\0", mvid.bytes_le)]
    offset = 16 + len(version) + 4 + sum(8 + len(name) for name, _ in streams)
    headers, bodies = b"", b""
    for name, body in streams:
        headers += (offset + len(bodies)).to_bytes(4, "little") + len(body).to_bytes(4, "little") + name
        bodies += body
    root = b"BSJB" + b"\1\0\1\0" + b"\0" * 4 + len(version).to_bytes(4, "little") + version
    return b"MZ" + root + b"\0\0" + len(streams).to_bytes(2, "little") + headers + bodies


def load_module():
    spec = importlib.util.spec_from_file_location("publish_r2fu_windows_release", SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_metadata(root: str, ros_distro: str, sha: str, release_tag: str) -> str:
    return (
        f"<{root}><ros2>{ros_distro}</ros2><version>"
        f"<sha>{sha}</sha><desc>{release_tag}</desc>"
        f"</version></{root}>"
    )


def write_typesupport_kit(
    artifact_root: pathlib.Path,
    *,
    ros_distro: str,
    release_tag: str,
    ros2cs_sha: str,
    ros2_for_unity_sha: str,
    runtime_zip_name: str,
    runtime_sha256: str,
    platform: str = "windows_x86_64",
    common_bytes: bytes | None = None,
    extra_files: dict[str, bytes] | None = None,
    toolchain: dict[str, object] | None = None,
    mvid: uuid.UUID = FIXTURE_MVID,
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """Write one valid typesupport kit ZIP and its sidecars matching a runtime ZIP."""
    output_dir = artifact_root / ros_distro / platform
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_name, sha_name, manifest_name = typesupport_kit.artifact_names(ros_distro, platform)
    zip_path, sha_path, manifest_path = output_dir / zip_name, output_dir / sha_name, output_dir / manifest_name

    common_data = assembly_bytes(mvid) if common_bytes is None else common_bytes
    files_data = {name: name.encode("utf-8") for name in (*typesupport_kit.REQUIRED_FILES, *typesupport_kit.LEGAL_ENTRIES)}
    files_data["lib/dotnet/ros2cs_common.dll"] = common_data
    if extra_files:
        files_data.update(extra_files)
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files_data.items())}
    inner = {
        "schemaVersion": typesupport_kit.SCHEMA_VERSION,
        "packageKind": typesupport_kit.PACKAGE_KIND,
        "rosDistro": ros_distro,
        "platform": platform,
        "releaseTag": release_tag,
        "createdAtLocal": "2026-12-30T12:00:00+00:00",
        "ros2_for_unity": {"branch": None, "commit": ros2_for_unity_sha, "statusShort": "", "dirty": False},
        "ros2cs": {"branch": None, "commit": ros2cs_sha, "statusShort": "", "dirty": False},
        "runtimeZip": {"fileName": runtime_zip_name, "sha256": runtime_sha256},
        "ros2csCommon": {"sha256": hashes["lib/dotnet/ros2cs_common.dll"], "mvid": str(mvid)},
        "toolchain": toolchain or {"cl": "cl.exe", "dotnetSdk": "11.0.100", "ros2Root": f"C:\\ros2_{ros_distro}\\ros2-windows"},
        "fileCount": len(hashes),
        "files": hashes,
    }
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files_data):
            archive.writestr(name, files_data[name])
        archive.writestr(typesupport_kit.MANIFEST_NAME, json.dumps(inner, indent=2) + "\n")
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")
    outer = {
        "artifactName": zip_name,
        "sha256": digest,
        "sizeBytes": zip_path.stat().st_size,
        "zipEntryCount": len(hashes) + 1,
        **inner,
    }
    manifest_path.write_text(json.dumps(outer, indent=2) + "\n", encoding="utf-8")
    return zip_path, sha_path, manifest_path


def write_release_artifact(
    module,
    artifact_root: pathlib.Path,
    *,
    ros_distro: str,
    release_tag: str,
    ros2cs_sha: str,
    ros2_for_unity_sha: str,
    platform: str = "windows_x86_64",
    include_kit: bool | None = None,
    toolchain: dict[str, object] | None = None,
) -> None:
    native_dir = "Linux" if platform == "ubuntu_wsl2_x86_64" else "Windows"
    artifact_name = f"Ros2ForUnity_{ros_distro}_standalone_{platform}.zip"
    output_dir = artifact_root / ros_distro / platform
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / artifact_name
    common_bytes = assembly_bytes()
    r2fu_metadata = write_metadata("ros2_for_unity", ros_distro, ros2_for_unity_sha, release_tag)
    ros2cs_metadata = write_metadata("ros2cs", ros_distro, ros2cs_sha, release_tag)
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("Ros2ForUnity/metadata_ros2_for_unity.xml", r2fu_metadata)
        archive.writestr("Ros2ForUnity/metadata_ros2cs.xml", ros2cs_metadata)
        archive.writestr("Ros2ForUnity/Plugins/metadata_ros2cs.xml", ros2cs_metadata)
        archive.writestr(f"Ros2ForUnity/Plugins/{native_dir}/x86_64/metadata_ros2cs.xml", ros2cs_metadata)
        archive.writestr("Ros2ForUnity/Plugins/ros2cs_common.dll", common_bytes)
        for name in ("builtin_interfaces", "std_msgs", "geometry_msgs", "sensor_msgs"):
            archive.writestr(f"Ros2ForUnity/Plugins/{name}_assembly.dll", f"lib/dotnet/{name}_assembly.dll".encode("utf-8"))
        for legal_path in module.REQUIRED_LEGAL_FILES:
            archive.writestr(legal_path, "text of " + legal_path)
        if native_dir == "Linux":
            indexes = "StreamingAssets/Ros2ForUnity/share/ament_index/resource_index"
            archive.writestr(f"{indexes}/packages/rmw_implementation", b"")
            archive.writestr(f"{indexes}/rmw_typesupport/rmw_fastrtps_cpp", b"fastrtps")

    digest = module.sha256_file(zip_path)
    (output_dir / artifact_name.replace(".zip", ".sha256.txt")).write_text(
        f"{digest}  {artifact_name}\n",
        encoding="utf-8",
    )
    resolved_toolchain = (
        toolchain
        if toolchain is not None
        else {"cl": "cl.exe", "dotnetSdk": "11.0.100", "ros2Root": f"C:\\ros2_{ros_distro}\\ros2-windows"}
    )
    manifest = {
        "artifactName": artifact_name,
        "rosDistro": ros_distro,
        "platform": platform,
        "sha256": digest,
        "runtimeBinaryHashes": {
            "Plugins/ros2cs_common.dll": hashlib.sha256(common_bytes).hexdigest(),
        },
        "toolchain": resolved_toolchain,
        "release": {
            "releaseTag": release_tag,
            "ros2csSha": ros2cs_sha,
            "ros2ForUnitySha": ros2_for_unity_sha,
            "ros2csReposPin": ros2cs_sha,
            "metadata": {
                "releaseTag": release_tag,
                "rosDistro": ros_distro,
                "ros2ForUnityMetadataPath": "metadata_ros2_for_unity.xml",
                "ros2csMetadataPaths": [
                    "metadata_ros2cs.xml",
                    "Plugins/metadata_ros2cs.xml",
                    f"Plugins/{native_dir}/x86_64/metadata_ros2cs.xml",
                ],
            },
        },
    }
    (output_dir / artifact_name.replace(".zip", ".manifest.json")).write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )
    should_write_kit = (platform == "windows_x86_64") if include_kit is None else include_kit
    if should_write_kit:
        write_typesupport_kit(
            artifact_root,
            ros_distro=ros_distro,
            release_tag=release_tag,
            ros2cs_sha=ros2cs_sha,
            ros2_for_unity_sha=ros2_for_unity_sha,
            runtime_zip_name=artifact_name,
            runtime_sha256=digest,
            platform=platform,
            common_bytes=common_bytes,
            toolchain=resolved_toolchain,
        )


def replace_archive_entry(zip_path: pathlib.Path, archive_path: str, contents: bytes) -> None:
    """Rewrite one ZIP entry without leaving duplicate names behind."""
    temporary_path = zip_path.with_suffix(".replacement.zip")
    with zipfile.ZipFile(zip_path) as source, zipfile.ZipFile(temporary_path, "w") as target:
        for entry in source.infolist():
            target.writestr(entry, contents if entry.filename == archive_path else source.read(entry.filename))
    os.replace(temporary_path, zip_path)


def rewrite_archive(zip_path: pathlib.Path, change) -> None:
    """Rewrite the ZIP through `change(entries)`, a list of (name, bytes) pairs, then refresh sidecar and manifest."""
    with zipfile.ZipFile(zip_path) as source:
        entries = [(entry.filename, source.read(entry.filename)) for entry in source.infolist()]
    entries = change(entries)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(zip_path, "w") as target:
            for name, contents in entries:
                target.writestr(name, contents)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    zip_path.with_name(zip_path.name.replace(".zip", ".sha256.txt")).write_text(
        f"{digest}  {zip_path.name}\n", encoding="utf-8")
    manifest_path = zip_path.with_name(zip_path.name.replace(".zip", ".manifest.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sha256"] = digest
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")


def write_passing_verification_ledger(
    artifact_root: pathlib.Path,
    *,
    release_tag: str,
    include_jazzy_wsl2: bool = False,
    test_source_commit: str = "release:fixture|r2fu:fixture",
) -> pathlib.Path:
    """Write a complete passing verification ledger bound to the fixture archives."""
    validate_dir = SCRIPTS_ROOT / "validate"
    if str(validate_dir) not in sys.path:
        sys.path.insert(0, str(validate_dir))
    import _verification_ledger as vl

    matrix_items = vl.load_matrix()
    platforms = {"windows_x86_64", "ubuntu_wsl2_x86_64"} if include_jazzy_wsl2 else {"windows_x86_64"}
    ledger = vl.empty_ledger(release_tag, vl.DEFAULT_MATRIX_PATH)
    for item in matrix_items:
        if item["platform"] not in platforms:
            continue
        zip_path = artifact_root / pathlib.PurePosixPath(str(item["zipRelativePath"]))
        if not zip_path.is_file():
            continue
        vl.record_attempt(ledger, str(item["id"]), {
            "status": "PASS",
            "startedAt": "2027-01-01T00:00:00+00:00",
            "finishedAt": "2027-01-01T00:00:01+00:00",
            "command": ["fixture"],
            "exitCode": 0,
            "logPath": None,
            "zipSha256": vl.sha256_file(zip_path),
            "itemDefinitionSha256": vl.item_definition_sha256(item),
            "unityVersion": item["unityVersion"],
            "rmw": item["rmw"],
            "testSourceCommit": test_source_commit,
        })
    out_path = artifact_root / "evidence" / vl.DEFAULT_LEDGER_FILENAME
    vl.save_ledger(out_path, ledger)
    return out_path


def write_all_artifacts(
    module, artifact_root: pathlib.Path, *, release_tag: str, ros2cs_sha: str, ros2_for_unity_sha: str
) -> None:
    for ros_distro in module.REQUIRED_ROS_DISTROS:
        write_release_artifact(
            module,
            artifact_root,
            ros_distro=ros_distro,
            release_tag=release_tag,
            ros2cs_sha=ros2cs_sha,
            ros2_for_unity_sha=ros2_for_unity_sha,
        )
    write_passing_verification_ledger(artifact_root, release_tag=release_tag)
