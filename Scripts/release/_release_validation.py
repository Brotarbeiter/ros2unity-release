#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Manifest, sidecar, metadata, binary-hash, and legal-file validation helpers for releases."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r2fu_zip import MAX_ARCHIVE_BYTES, file_blocks, member_blocks, read_metadata  # noqa: E402

DEFAULT_REPOSITORY = "Brotarbeiter/ros2-for-unity"
DEFAULT_PLATFORM = "windows_x86_64"
REQUIRED_ROS_DISTROS = ("humble", "jazzy", "lyrical")
WSL2_PLATFORM = "ubuntu_wsl2_x86_64"
WINDOWS_LANES = tuple((distro, DEFAULT_PLATFORM) for distro in REQUIRED_ROS_DISTROS)
WSL2_LANE = ("jazzy", WSL2_PLATFORM)
RELEASE_TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:-[A-Za-z0-9_.-]+)?$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SOURCE_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY_RE = re.compile(r"[\w.-]+/[\w.-]+", re.ASCII)
ATTESTATION_NAMESPACE = "ros2unity-release"
ATTESTATION_SIGNER = "r2fu-release-builder"
MAX_SIDECAR_BYTES = 256 * 1024
ARCHIVE_ROOT = "Ros2ForUnity"
R2FU_METADATA_PATH = "metadata_ros2_for_unity.xml"
ROS2CS_METADATA_PATHS = (
    "metadata_ros2cs.xml",
    "Plugins/metadata_ros2cs.xml",
    "Plugins/Windows/x86_64/metadata_ros2cs.xml",
)
RUNTIME_BINARY_HASHES_KEY = "runtimeBinaryHashes"
REQUIRED_RUNTIME_BINARY_HASHES = (
    "Plugins/ros2cs_common.dll",
)
REQUIRED_LEGAL_FILES = (
    f"{ARCHIVE_ROOT}/LICENSE.AL2",
    f"{ARCHIVE_ROOT}/NOTICE",
    f"{ARCHIVE_ROOT}/THIRD_PARTY_NOTICES.md",
)


@dataclass(frozen=True)
class ReleaseArtifact:
    """One verified distro-specific ZIP, its source commits, and its optional typesupport kit."""

    ros_distro: str
    zip_path: pathlib.Path
    sha256_path: pathlib.Path
    manifest_path: pathlib.Path
    ros2cs_sha: str
    ros2_for_unity_sha: str
    sha256: str = ""
    ros2cs_common_sha256: str = ""
    toolchain: dict[str, object] | None = None
    kit: object | None = None


def artifact_paths(
    artifact_root: pathlib.Path, ros_distro: str, platform: str = DEFAULT_PLATFORM
) -> tuple[pathlib.Path, ...]:
    directory = artifact_root / ros_distro / platform
    basename = artifact_basename(ros_distro, platform)
    return tuple(directory / f"{basename}.{extension}" for extension in ("zip", "sha256.txt", "manifest.json"))


def workspace_root() -> pathlib.Path:
    """Return the root of the release workspace containing this script."""
    return pathlib.Path(__file__).resolve().parents[2]


def default_artifact_root() -> pathlib.Path:
    """Return the common parent directory of release ZIPs."""
    return workspace_root() / "artifacts" / "ros2-for-unity"


def artifact_basename(ros_distro: str, platform: str = DEFAULT_PLATFORM) -> str:
    """Return the stable filename stem for one standalone release ZIP."""
    return f"Ros2ForUnity_{ros_distro}_standalone_{platform}"


def ros2cs_metadata_paths(platform: str) -> tuple[str, ...]:
    if platform == WSL2_PLATFORM:
        return (*ROS2CS_METADATA_PATHS[:-1], "Plugins/Linux/x86_64/metadata_ros2cs.xml")
    return ROS2CS_METADATA_PATHS


def sha256_file(path: pathlib.Path) -> str:
    """Calculate the lowercase SHA-256 digest of a packaged ZIP."""
    digest = hashlib.sha256()
    limit = MAX_ARCHIVE_BYTES if path.suffix == ".zip" else MAX_SIDECAR_BYTES
    for chunk in file_blocks(path, limit):
        digest.update(chunk)
    return digest.hexdigest()


def require_text(mapping: dict[str, object], key: str, label: str) -> str:
    """Read one required non-empty string from JSON-derived metadata."""
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"{label} is missing '{key}'.")
    return value


def require_mapping(mapping: dict[str, object], key: str, label: str) -> dict[str, object]:
    """Read one required object from JSON-derived metadata."""
    value = mapping.get(key)
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} is missing {key}.")
    return value


def read_small_file(path: pathlib.Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(MAX_SIDECAR_BYTES + 1)
    if len(data) > MAX_SIDECAR_BYTES:
        raise RuntimeError(f"File exceeds the release size limit: {path}")
    return data


def read_sha256_sidecar(path: pathlib.Path) -> str:
    """Read the digest from a standard '<hash>  <filename>' sidecar file."""
    try:
        first_field = read_small_file(path).decode("utf-8").split(maxsplit=1)[0].lower()
    except (OSError, IndexError) as error:
        raise RuntimeError(f"Cannot read SHA256 sidecar '{path}': {error}") from error
    if not SHA256_RE.fullmatch(first_field):
        raise RuntimeError(f"SHA256 sidecar '{path}' does not begin with a valid SHA-256 digest.")
    return first_field


def read_manifest(path: pathlib.Path) -> dict[str, object]:
    """Load an artifact manifest with a clear release-facing error message."""
    try:
        manifest = json.loads(read_small_file(path))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Cannot read manifest '{path}': {error}") from error
    if not isinstance(manifest, dict):
        raise RuntimeError(f"Manifest '{path}' must contain a JSON object.")
    return manifest


def require_runtime_binary_hashes(manifest: dict[str, object], label: str) -> dict[str, str]:
    """Read release-critical staged DLL hashes that must match the packaged ZIP entries."""
    hashes = require_mapping(manifest, RUNTIME_BINARY_HASHES_KEY, label)
    result: dict[str, str] = {}
    for relative_path in REQUIRED_RUNTIME_BINARY_HASHES:
        digest = require_text(hashes, relative_path, label).lower()
        if not SHA256_RE.fullmatch(digest):
            raise RuntimeError(f"{label} has an invalid runtime binary SHA256 for '{relative_path}'.")
        result[relative_path] = digest
    return result


def read_archive_metadata(
    archive: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo], relative_path: str
) -> dict[str, str]:
    """Read one metadata identity from the packaged Unity asset, not its staging tree."""
    archive_path = f"{ARCHIVE_ROOT}/{relative_path}"
    try:
        root = read_metadata(archive, members[archive_path])
    except (KeyError, ET.ParseError) as error:
        raise RuntimeError(f"Release ZIP is missing or has invalid metadata '{archive_path}': {error}") from error
    values = {
        "root": root.tag,
        "rosDistro": (root.findtext("ros2") or "").strip(),
        "sha": (root.findtext("version/sha") or "").strip(),
        "releaseTag": (root.findtext("version/desc") or "").strip(),
    }
    missing = [key for key, value in values.items() if not value]
    if missing:
        raise RuntimeError(
            f"Release ZIP metadata '{archive_path}' is missing required field(s): {', '.join(missing)}."
        )
    return values


def validate_archive_metadata(
    archive: zipfile.ZipFile,
    members: dict[str, zipfile.ZipInfo],
    *,
    ros_distro: str,
    release_tag: str,
    ros2cs_sha: str,
    ros2_for_unity_sha: str,
    platform: str = DEFAULT_PLATFORM,
) -> None:
    """Require all archived metadata copies to match their declared release provenance."""
    checks = [
        ("ros2-for-unity", R2FU_METADATA_PATH, "ros2_for_unity", ros2_for_unity_sha),
        *[("ros2cs", path, "ros2cs", ros2cs_sha) for path in ros2cs_metadata_paths(platform)],
    ]
    errors = []
    for component, relative_path, expected_root, expected_sha in checks:
        try:
            identity = read_archive_metadata(archive, members, relative_path)
        except RuntimeError as error:
            errors.append(str(error))
            continue
        archive_path = f"{ARCHIVE_ROOT}/{relative_path}"
        if identity["root"] != expected_root:
            errors.append(f"{archive_path}: expected root '{expected_root}', found '{identity['root']}'.")
        if identity["rosDistro"] != ros_distro:
            errors.append(f"{archive_path}: expected ROS distro '{ros_distro}', found '{identity['rosDistro']}'.")
        if identity["sha"] != expected_sha:
            errors.append(f"{archive_path}: expected {component} SHA '{expected_sha}', found '{identity['sha']}'.")
        if identity["releaseTag"] != release_tag:
            errors.append(f"{archive_path}: expected release tag '{release_tag}', found '{identity['releaseTag']}'.")

    if errors:
        detail = "\n".join(f"  - {error}" for error in errors)
        raise RuntimeError(f"Release ZIP metadata validation failed:\n{detail}")


def validate_archive_binary_hashes(
    archive: zipfile.ZipFile, members: dict[str, zipfile.ZipInfo], expected_hashes: dict[str, str]
) -> None:
    """Require each release-critical ZIP entry to match the staged DLL hash in its manifest."""
    errors = []
    for relative_path, expected_digest in expected_hashes.items():
        archive_path = f"{ARCHIVE_ROOT}/{relative_path}"
        entry = members.get(archive_path)
        if entry is None:
            errors.append(f"Release ZIP is missing runtime binary '{archive_path}'.")
            continue
        digest = hashlib.sha256()
        for block in member_blocks(archive, entry):
            digest.update(block)
        actual_digest = digest.hexdigest()
        if actual_digest != expected_digest:
            errors.append(f"{archive_path}: expected SHA256 '{expected_digest}', found '{actual_digest}'.")

    if errors:
        detail = "\n".join(f"  - {error}" for error in errors)
        raise RuntimeError(f"Release ZIP runtime binary validation failed:\n{detail}")


def validate_archive_legal_files(members: dict[str, zipfile.ZipInfo]) -> None:
    """Require exactly one non-empty entry for each licence and notice file."""
    errors = []
    for archive_path in REQUIRED_LEGAL_FILES:
        entry = members.get(archive_path)
        if entry is None:
            errors.append(f"Release ZIP is missing '{archive_path}'.")
        elif entry.file_size == 0:
            errors.append(f"Release ZIP entry '{archive_path}' is empty.")

    if errors:
        detail = "\n".join(f"  - {error}" for error in errors)
        raise RuntimeError(f"Release ZIP licence validation failed:\n{detail}")


