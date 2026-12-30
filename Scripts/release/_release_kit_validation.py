#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Validation helpers for typesupport kit archives published alongside Windows runtime ZIPs."""

from __future__ import annotations

from dataclasses import dataclass
import json
import pathlib
import sys
import uuid
import zipfile

SCRIPTS_ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE_DIR = SCRIPTS_ROOT / "package"
for _path in (str(SCRIPTS_ROOT), str(PACKAGE_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import package_r2fu_typesupport_kit as typesupport_kit  # noqa: E402
from r2fu_zip import MAX_ARCHIVE_BYTES, checked_zip, file_blocks, member_blocks  # noqa: E402

from _release_validation import (  # noqa: E402
    DEFAULT_PLATFORM,
    MAX_SIDECAR_BYTES,
    read_sha256_sidecar,
    require_mapping,
    require_text,
)

# Full distro kits carry ~9,000+ file hashes (~1.2 MB JSON), above MAX_SIDECAR_BYTES.
MAX_KIT_MANIFEST_BYTES = 16 * 1024**2
OUTER_ONLY_KEYS = ("artifactName", "sha256", "sizeBytes", "zipEntryCount")


@dataclass(frozen=True)
class KitArtifact:
    """One verified typesupport kit ZIP and its sidecars."""

    ros_distro: str
    zip_path: pathlib.Path
    sha256_path: pathlib.Path
    manifest_path: pathlib.Path
    sha256: str


def kit_artifact_paths(
    artifact_root: pathlib.Path, ros_distro: str, platform: str = DEFAULT_PLATFORM
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    directory = artifact_root / ros_distro / platform
    return tuple(directory / name for name in typesupport_kit.artifact_names(ros_distro, platform))


def kit_file_limit(path: pathlib.Path) -> int:
    if path.suffix == ".zip":
        return MAX_ARCHIVE_BYTES
    if path.name.endswith(".manifest.json"):
        return MAX_KIT_MANIFEST_BYTES
    return MAX_SIDECAR_BYTES


def read_kit_manifest(path: pathlib.Path) -> dict[str, object]:
    data = b"".join(file_blocks(path, MAX_KIT_MANIFEST_BYTES))
    try:
        manifest = json.loads(data)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Cannot parse kit manifest '{path}': {error}") from error
    if not isinstance(manifest, dict):
        raise RuntimeError(f"Kit manifest '{path}' must contain a JSON object.")
    return manifest


def read_inner_kit_manifest(zip_path: pathlib.Path) -> tuple[dict[str, object], int]:
    try:
        with checked_zip(zip_path, typesupport_kit.KIT_ROOTS, typesupport_kit.KIT_ROOT_FILES) as (archive, members):
            entry = members.get(typesupport_kit.MANIFEST_NAME)
            if entry is None or entry.is_dir():
                raise RuntimeError(f"Kit ZIP '{zip_path}' is missing '{typesupport_kit.MANIFEST_NAME}'.")
            if entry.file_size > MAX_KIT_MANIFEST_BYTES:
                raise RuntimeError(f"Inner kit manifest exceeds size limit in '{zip_path}'.")
            data = b"".join(member_blocks(archive, entry))
            entry_count = len(members)
    except (OSError, zipfile.BadZipFile) as error:
        raise RuntimeError(f"Cannot read kit ZIP '{zip_path}': {error}") from error
    try:
        inner = json.loads(data)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Invalid '{typesupport_kit.MANIFEST_NAME}' in '{zip_path}': {error}") from error
    if not isinstance(inner, dict):
        raise RuntimeError(f"'{typesupport_kit.MANIFEST_NAME}' in '{zip_path}' must contain a JSON object.")
    return inner, entry_count


def _validate_manifest_identity(
    outer: dict[str, object],
    inner: dict[str, object],
    *,
    manifest_path: pathlib.Path,
    zip_path: pathlib.Path,
    digest: str,
    size_bytes: int,
    entry_count: int,
    ros_distro: str,
    platform: str,
    release_tag: str,
    runtime_zip_name: str,
    runtime_sha256: str,
    runtime_common_sha256: str,
    runtime_toolchain: dict[str, object] | None,
    ros2cs_sha: str,
    ros2_for_unity_sha: str,
) -> str:
    label = str(manifest_path)
    if any(key in inner for key in OUTER_ONLY_KEYS):
        raise RuntimeError(f"Inner kit manifest for '{zip_path}' must not contain outer archive metadata.")
    if require_text(outer, "artifactName", label) != zip_path.name:
        raise RuntimeError(f"Kit manifest '{label}' does not identify '{zip_path.name}'.")
    if require_text(outer, "sha256", label) != digest:
        raise RuntimeError(f"Kit manifest '{label}' SHA256 does not match '{zip_path}'.")
    if outer.get("sizeBytes") != size_bytes or isinstance(outer.get("sizeBytes"), bool):
        raise RuntimeError(f"Kit manifest '{label}' sizeBytes does not match '{zip_path}'.")
    if outer.get("zipEntryCount") != entry_count or isinstance(outer.get("zipEntryCount"), bool):
        raise RuntimeError(f"Kit manifest '{label}' zipEntryCount does not match '{zip_path}'.")
    outer_body = {key: value for key, value in outer.items() if key not in OUTER_ONLY_KEYS}
    if outer_body != inner:
        raise RuntimeError(f"Kit manifest '{label}' does not match embedded '{typesupport_kit.MANIFEST_NAME}'.")

    if outer.get("schemaVersion") != typesupport_kit.SCHEMA_VERSION or isinstance(outer.get("schemaVersion"), bool):
        raise RuntimeError(f"Kit manifest '{label}' has unsupported schemaVersion.")
    if require_text(outer, "packageKind", label) != typesupport_kit.PACKAGE_KIND:
        raise RuntimeError(f"Kit manifest '{label}' has wrong packageKind.")
    if require_text(outer, "rosDistro", label) != ros_distro:
        raise RuntimeError(f"Kit manifest '{label}' does not identify ROS distro '{ros_distro}'.")
    if require_text(outer, "platform", label) != platform:
        raise RuntimeError(f"Kit manifest '{label}' does not identify platform '{platform}'.")
    if require_text(outer, "releaseTag", label) != release_tag:
        raise RuntimeError(f"Kit manifest '{label}' does not identify release tag '{release_tag}'.")

    ros2cs_info = require_mapping(outer, "ros2cs", label)
    r2fu_info = require_mapping(outer, "ros2_for_unity", label)
    if require_text(ros2cs_info, "commit", label) != ros2cs_sha:
        raise RuntimeError(f"Kit manifest '{label}' ros2cs commit does not match runtime release SHA.")
    if require_text(r2fu_info, "commit", label) != ros2_for_unity_sha:
        raise RuntimeError(f"Kit manifest '{label}' ros2-for-unity commit does not match runtime release SHA.")

    runtime_ref = require_mapping(outer, "runtimeZip", label)
    if require_text(runtime_ref, "fileName", label) != runtime_zip_name:
        raise RuntimeError(f"Kit manifest '{label}' runtimeZip fileName does not match '{runtime_zip_name}'.")
    if require_text(runtime_ref, "sha256", label) != runtime_sha256:
        raise RuntimeError(f"Kit manifest '{label}' runtimeZip SHA256 does not match the runtime ZIP in this release.")

    common_ref = require_mapping(outer, "ros2csCommon", label)
    if require_text(common_ref, "sha256", label) != runtime_common_sha256:
        raise RuntimeError(f"Kit manifest '{label}' ros2csCommon SHA256 does not match the runtime ZIP.")
    mvid_text = require_text(common_ref, "mvid", label)
    try:
        uuid.UUID(mvid_text)
    except ValueError as error:
        raise RuntimeError(f"Kit manifest '{label}' ros2csCommon mvid is invalid: '{mvid_text}'.") from error

    toolchain = require_mapping(outer, "toolchain", label)
    require_text(toolchain, "dotnetSdk", label)
    ros2_root = require_text(toolchain, "ros2Root", label)
    if not isinstance(runtime_toolchain, dict):
        raise RuntimeError(f"Runtime manifest for '{runtime_zip_name}' is missing toolchain.")
    if toolchain != runtime_toolchain:
        diff_keys = sorted(
            key for key in set(toolchain) | set(runtime_toolchain)
            if toolchain.get(key) != runtime_toolchain.get(key)
        )
        raise RuntimeError(
            f"Kit manifest '{label}' toolchain does not match runtime manifest toolchain ({', '.join(diff_keys)})."
        )
    return ros2_root


def validate_kit_artifact(
    artifact_root: pathlib.Path,
    runtime_artifact,
    release_tag: str,
    *,
    platform: str = DEFAULT_PLATFORM,
) -> KitArtifact:
    """Validate one Windows typesupport kit ZIP, sidecars, manifest, and runtime pairing."""
    ros_distro = runtime_artifact.ros_distro
    zip_path, sha256_path, manifest_path = kit_artifact_paths(artifact_root, ros_distro, platform)
    missing = [str(path) for path in (zip_path, sha256_path, manifest_path) if not path.is_file()]
    if missing:
        raise RuntimeError(
            "Typesupport kit is missing required file(s):\n" + "\n".join(f"  - {path}" for path in missing)
        )

    digest = typesupport_kit.sha256_file(zip_path)
    if zip_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise RuntimeError(f"Kit ZIP exceeds the release size limit: {zip_path}")
    sidecar_digest = read_sha256_sidecar(sha256_path)
    if sidecar_digest != digest:
        raise RuntimeError(f"SHA256 sidecar mismatch for '{zip_path}': expected '{digest}', found '{sidecar_digest}'.")

    outer = read_kit_manifest(manifest_path)
    inner, entry_count = read_inner_kit_manifest(zip_path)
    ros2_root = _validate_manifest_identity(
        outer,
        inner,
        manifest_path=manifest_path,
        zip_path=zip_path,
        digest=digest,
        size_bytes=zip_path.stat().st_size,
        entry_count=entry_count,
        ros_distro=ros_distro,
        platform=platform,
        release_tag=release_tag,
        runtime_zip_name=runtime_artifact.zip_path.name,
        runtime_sha256=runtime_artifact.sha256,
        runtime_common_sha256=runtime_artifact.ros2cs_common_sha256,
        runtime_toolchain=runtime_artifact.toolchain,
        ros2cs_sha=runtime_artifact.ros2cs_sha,
        ros2_for_unity_sha=runtime_artifact.ros2_for_unity_sha,
    )

    try:
        hashes, mvid = typesupport_kit.verify_kit(
            zip_path,
            runtime_artifact.zip_path,
            ros_distro=ros_distro,
            ros2_root=ros2_root,
            ignore_paths=frozenset({typesupport_kit.MANIFEST_NAME}),
        )
    except (OSError, zipfile.BadZipFile) as error:
        raise RuntimeError(f"Cannot verify kit ZIP '{zip_path}': {error}") from error

    recorded_files = inner.get("files")
    if not isinstance(recorded_files, dict) or recorded_files != hashes:
        raise RuntimeError(f"Kit manifest '{manifest_path}' file hashes do not match '{zip_path}'.")
    if inner.get("fileCount") != len(hashes) or isinstance(inner.get("fileCount"), bool):
        raise RuntimeError(f"Kit manifest '{manifest_path}' fileCount does not match '{zip_path}'.")
    if entry_count != len(hashes) + 1:
        raise RuntimeError(f"Kit ZIP '{zip_path}' entry count does not match recorded files.")

    common_ref = require_mapping(outer, "ros2csCommon", str(manifest_path))
    if hashes["lib/dotnet/ros2cs_common.dll"] != runtime_artifact.ros2cs_common_sha256:
        raise RuntimeError(f"Kit ZIP '{zip_path}' ros2cs_common.dll does not match runtime ZIP.")
    if mvid != require_text(common_ref, "mvid", str(manifest_path)):
        raise RuntimeError(f"Kit manifest '{manifest_path}' ros2csCommon mvid does not match '{zip_path}'.")
    return KitArtifact(ros_distro, zip_path, sha256_path, manifest_path, digest)
