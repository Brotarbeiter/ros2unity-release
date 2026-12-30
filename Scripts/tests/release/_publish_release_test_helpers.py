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
import warnings
import zipfile

SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "release" / "publish_r2fu_windows_release.py"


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


def write_release_artifact(
    module,
    artifact_root: pathlib.Path,
    *,
    ros_distro: str,
    release_tag: str,
    ros2cs_sha: str,
    ros2_for_unity_sha: str,
    platform: str = "windows_x86_64",
) -> None:
    native_dir = "Linux" if platform == "ubuntu_wsl2_x86_64" else "Windows"
    artifact_name = f"Ros2ForUnity_{ros_distro}_standalone_{platform}.zip"
    output_dir = artifact_root / ros_distro / platform
    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / artifact_name
    r2fu_metadata = write_metadata("ros2_for_unity", ros_distro, ros2_for_unity_sha, release_tag)
    ros2cs_metadata = write_metadata("ros2cs", ros_distro, ros2cs_sha, release_tag)
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("Ros2ForUnity/metadata_ros2_for_unity.xml", r2fu_metadata)
        archive.writestr("Ros2ForUnity/metadata_ros2cs.xml", ros2cs_metadata)
        archive.writestr("Ros2ForUnity/Plugins/metadata_ros2cs.xml", ros2cs_metadata)
        archive.writestr(f"Ros2ForUnity/Plugins/{native_dir}/x86_64/metadata_ros2cs.xml", ros2cs_metadata)
        archive.writestr("Ros2ForUnity/Plugins/ros2cs_common.dll", b"ros2cs-common-assembly")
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
    manifest = {
        "artifactName": artifact_name,
        "rosDistro": ros_distro,
        "platform": platform,
        "sha256": digest,
        "runtimeBinaryHashes": {
            "Plugins/ros2cs_common.dll": module.hashlib.sha256(b"ros2cs-common-assembly").hexdigest(),
        },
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




def write_all_artifacts(module, artifact_root: pathlib.Path, *, release_tag: str, ros2cs_sha: str, ros2_for_unity_sha: str) -> None:
    for ros_distro in module.REQUIRED_ROS_DISTROS:
        write_release_artifact(
            module,
            artifact_root,
            ros_distro=ros_distro,
            release_tag=release_tag,
            ros2cs_sha=ros2cs_sha,
            ros2_for_unity_sha=ros2_for_unity_sha,
        )
