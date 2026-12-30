#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0
#
# Modifications by Jianbin Liu:
# - Added opt-in release metadata provenance validation.
# - Records release-critical staged DLL hashes in the artifact manifest.
# - Records isolated worktree source roots when a parallel release matrix supplies them.
# - Adds the ROS2 For Unity licence, notice and third-party notices to the zip.
# - Packages the typesupport kit of the same build together with the zip.
# - --r2fu-root selects the checkout that supplies them for standalone CLI runs.

"""Package the staged Ros2ForUnity Windows asset as a release zip."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parents[1]), str(pathlib.Path(__file__).resolve().parent)]
import package_r2fu_typesupport_kit as typesupport_kit
from verify_r2fu_windows_native_loads import verify_native_dll_loads
from r2fu_zip import (
    ASSET_ROOT,
    checked_zip,
    iter_asset_files,
    open_package_file,
    package_root,
    sha256_file,
    write_entries,
)

from _windows_zip_fs import (  # noqa: E402
    COMMON_REQUIRED_FILES,
    FORBIDDEN_ENTRY_TOKENS,
    HUMBLE_REQUIRED_FILES,
    JAZZY_REQUIRED_FILES,
    LEGAL_FILES,
    LYRICAL_REQUIRED_FILES,
    ROS2CS_METADATA_PATHS,
    ROS2_FOR_UNITY_METADATA_PATH,
    RUNTIME_BINARY_IDENTITY_PATHS,
    backup_existing_outputs,
    count_managed_plugins,
    count_metadata_files,
    count_native_plugins,
    count_resource_index_files,
    iter_package_files,
    legal_files,
    relative_zip_name,
    validation_toolchain,
)

DEFAULT_ARTIFACT_BASENAME = "Ros2ForUnity_jazzy_standalone_windows_x86_64"
DEFAULT_ROS_DISTRO = "jazzy"
DEFAULT_PLATFORM = "windows_x86_64"
PACKAGE_KIND = "standalone_unity_asset_zip"
# Test-fixture interfaces must never ship in standalone release artifacts.

class PackageResult:
    def __init__(self, zip_path: pathlib.Path, sha256_path: pathlib.Path, manifest_path: pathlib.Path, sha256: str):
        self.zip_path = zip_path
        self.sha256_path = sha256_path
        self.manifest_path = manifest_path
        self.sha256 = sha256
        self.kit_zip_path: pathlib.Path | None = None
        self.native_load_check: dict[str, object] | None = None


def workspace_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[2]


def source_repo(name: str) -> pathlib.Path:
    root = workspace_root()
    third_party = root / "third-party" / name
    if third_party.exists():
        return third_party
    return root / name


def default_asset_dir() -> pathlib.Path:
    return source_repo("ros2-for-unity") / "install" / "asset" / "Ros2ForUnity"


def default_output_dir() -> pathlib.Path:
    return workspace_root() / "artifacts" / "ros2-for-unity" / DEFAULT_ROS_DISTRO / DEFAULT_PLATFORM


def run_git(repo: pathlib.Path, *args: str) -> str | None:
    if not repo.exists():
        return None
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return completed.stdout.strip()


def git_info(repo: pathlib.Path) -> dict[str, str | None]:
    status_short = run_git(repo, "status", "--short")
    return {
        "branch": run_git(repo, "branch", "--show-current"),
        "commit": run_git(repo, "rev-parse", "HEAD"),
        "statusShort": status_short,
        "dirty": bool(status_short),
    }



def write_zip(asset_dir: pathlib.Path, zip_path: pathlib.Path, legal: list[pathlib.Path] | None = None) -> int:
    """Zip the asset; each legal file goes to the asset root and replaces an asset file of the same name."""
    legal_entries = {f"{ASSET_ROOT}/{path.name}": path for path in legal or []}
    entries = {relative_zip_name(asset_dir, path): path for path in iter_package_files(asset_dir)}
    entries.update(legal_entries)
    write_entries(zip_path, entries)
    return len(entries)



def runtime_binary_hashes(asset_dir: pathlib.Path) -> dict[str, str]:
    """Return SHA-256 identities for release-critical DLLs in the staged Unity asset."""
    hashes: dict[str, str] = {}
    for relative_path in RUNTIME_BINARY_IDENTITY_PATHS:
        file_path = asset_dir / pathlib.PurePosixPath(relative_path)
        if not file_path.is_file():
            raise RuntimeError(f"Cannot record runtime binary identity; missing '{file_path}'.")
        digest = hashlib.sha256()
        with open_package_file(file_path) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        hashes[relative_path] = digest.hexdigest()
    return hashes



def required_files_for_distro(ros_distro: str) -> list[str]:
    if ros_distro == "lyrical":
        return COMMON_REQUIRED_FILES + LYRICAL_REQUIRED_FILES
    if ros_distro == "humble":
        return COMMON_REQUIRED_FILES + HUMBLE_REQUIRED_FILES
    return COMMON_REQUIRED_FILES + JAZZY_REQUIRED_FILES


def missing_required_files(asset_dir: pathlib.Path, ros_distro: str) -> list[str]:
    missing = []
    for item in required_files_for_distro(ros_distro):
        relative = pathlib.PurePosixPath(item)
        root = asset_dir.parent if relative.parts[0] == "StreamingAssets" else asset_dir
        if not (root / relative).is_file():
            missing.append(item)
    return missing


def forbidden_entries(names: list[str]) -> list[str]:
    """Return any archive or asset relative paths belonging to excluded test fixtures."""
    return sorted(
        name
        for name in names
        if any(token in name.lower() for token in FORBIDDEN_ENTRY_TOKENS)
    )


def validate_runtime_closure(asset_dir: pathlib.Path, ros_distro: str) -> None:
    missing = missing_required_files(asset_dir, ros_distro)
    files = iter_asset_files(asset_dir)
    forbidden = forbidden_entries([path.relative_to(asset_dir).as_posix() for path in files])
    if forbidden:
        forbidden_list = "\n".join(f"  - {item}" for item in forbidden)
        raise RuntimeError(
            "Forbidden test-fixture files found under "
            f"{asset_dir}:\n{forbidden_list}"
        )
    resource_index_count = count_resource_index_files(files, asset_dir)
    metadata_count = count_metadata_files(files)
    if resource_index_count == 0 and metadata_count == 0:
        missing.append("share/ament_index/resource_index or metadata_*.xml")

    if missing:
        missing_list = "\n".join(f"  - {item}" for item in missing)
        raise RuntimeError(
            "Required artifact files are missing under "
            f"{asset_dir}:\n{missing_list}"
        )


def read_metadata_identity(path: pathlib.Path) -> dict[str, str]:
    """Read the ROS distro and source identity embedded in one metadata file."""
    try:
        with open_package_file(path) as stream:
            root = ET.parse(stream).getroot()
    except (OSError, ET.ParseError) as error:
        raise RuntimeError(f"Cannot parse release metadata '{path}': {error}") from error

    values = {
        "root": root.tag,
        "rosDistro": root.findtext("ros2", default="").strip(),
        "sha": root.findtext("version/sha", default="").strip(),
        "releaseTag": root.findtext("version/desc", default="").strip(),
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise RuntimeError(
            f"Release metadata '{path}' is missing required field(s): {', '.join(missing)}."
        )
    return values


def validate_release_metadata(
    asset_dir: pathlib.Path,
    *,
    ros_distro: str,
    release_tag: str,
    ros2cs_sha: str,
    ros2_for_unity_sha: str,
) -> dict[str, object]:
    """Fail closed unless every packaged metadata copy identifies this release."""
    asset_dir = package_root(asset_dir)
    checks = [
        ("ros2-for-unity", ROS2_FOR_UNITY_METADATA_PATH, "ros2_for_unity", ros2_for_unity_sha),
        *[("ros2cs", path, "ros2cs", ros2cs_sha) for path in ROS2CS_METADATA_PATHS],
    ]
    errors = []
    for component, relative_path, expected_root, expected_sha in checks:
        path = asset_dir / relative_path
        try:
            identity = read_metadata_identity(path)
        except RuntimeError as error:
            errors.append(str(error))
            continue

        if identity["root"] != expected_root:
            errors.append(
                f"{path}: expected root '{expected_root}', found '{identity['root']}'."
            )
        if identity["rosDistro"] != ros_distro:
            errors.append(
                f"{path}: expected ROS distro '{ros_distro}', found '{identity['rosDistro']}'."
            )
        if identity["sha"] != expected_sha:
            errors.append(
                f"{path}: expected {component} SHA '{expected_sha}', found '{identity['sha']}'."
            )
        if identity["releaseTag"] != release_tag:
            errors.append(
                f"{path}: expected release tag '{release_tag}', found '{identity['releaseTag']}'."
            )

    if errors:
        detail = "\n".join(f"  - {error}" for error in errors)
        raise RuntimeError(f"Release metadata validation failed:\n{detail}")

    return {
        "releaseTag": release_tag,
        "rosDistro": ros_distro,
        "ros2ForUnityMetadataPath": str(ROS2_FOR_UNITY_METADATA_PATH),
        "ros2csMetadataPaths": [str(path) for path in ROS2CS_METADATA_PATHS],
    }


def write_manifest(
    manifest_path: pathlib.Path,
    *,
    asset_dir: pathlib.Path,
    output_dir: pathlib.Path,
    artifact_name: str,
    zip_path: pathlib.Path,
    sha256: str,
    size_bytes: int,
    zip_entry_count: int,
    ros_distro: str,
    platform: str,
    backup_dir: pathlib.Path | None,
    validation_summary_path: pathlib.Path | None,
    release_provenance: dict[str, object] | None,
    ros2_for_unity_root: pathlib.Path | None,
    ros2cs_root: pathlib.Path | None,
    native_load_check: dict[str, object] | None = None,
) -> None:
    files = iter_asset_files(asset_dir)
    # Matrix worktrees are the build inputs; report their identities rather than the idle canonical checkout.
    ros2_for_unity = git_info((ros2_for_unity_root or source_repo("ros2-for-unity")).resolve())
    ros2cs = git_info((ros2cs_root or source_repo("ros2cs")).resolve())
    resource_index_count = count_resource_index_files(files, asset_dir)
    metadata_count = count_metadata_files(files)
    binary_hashes = runtime_binary_hashes(asset_dir)
    manifest = {
        "artifactName": artifact_name,
        "artifactPath": str(zip_path),
        "createdAtLocal": dt.datetime.now().astimezone().isoformat(),
        "rosDistro": ros_distro,
        "platform": platform,
        "packageKind": PACKAGE_KIND,
        "sha256": sha256,
        "sizeBytes": size_bytes,
        "zipEntryCount": zip_entry_count,
        "assetFileCount": len(files),
        "managedPluginFileCount": count_managed_plugins(files, asset_dir),
        "nativePluginFileCount": count_native_plugins(files, asset_dir),
        "resourceIndexFileCount": resource_index_count,
        "metadataFileCount": metadata_count,
        "runtimeBinaryHashes": binary_hashes,
        "ros2_for_unity": ros2_for_unity,
        "ros2cs": ros2cs,
        "source": {
            "ros2ForUnity": ros2_for_unity,
            "ros2cs": ros2cs,
        },
        "validation": {
            "assetSanity": "required managed/native DLL closure spot checks passed",
            "runtimeBinaryHashes": binary_hashes,
            "requiredFiles": required_files_for_distro(ros_distro),
            "resourceIndexFileCount": resource_index_count,
            "metadataFileCount": metadata_count,
            "summaryPath": str(validation_summary_path) if validation_summary_path else None,
        },
        "boundaries": [
            "Zip was generated from ros2-for-unity/install/asset/Ros2ForUnity.",
            "LICENSE.AL2, NOTICE and THIRD_PARTY_NOTICES.md in Ros2ForUnity/ come from the ros2-for-unity source root.",
            "SHA256 identifies this packaging snapshot.",
            "Unity Editor Play/Stop runtime smoke is not run by this packaging script.",
        ],
    }
    manifest["toolchain"] = validation_toolchain(validation_summary_path)
    if native_load_check is not None:
        manifest["validation"]["nativeLoadCheck"] = native_load_check
    if backup_dir is not None:
        manifest["previousArtifactBackup"] = str(backup_dir)
    if release_provenance is not None:
        manifest["release"] = release_provenance

    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def package_asset(
    *,
    asset_dir: pathlib.Path,
    output_dir: pathlib.Path,
    artifact_basename: str = DEFAULT_ARTIFACT_BASENAME,
    ros_distro: str = DEFAULT_ROS_DISTRO,
    platform: str = DEFAULT_PLATFORM,
    backup_existing: bool = True,
    check_required: bool = False,
    validation_summary_path: pathlib.Path | None = None,
    release_provenance: dict[str, object] | None = None,
    ros2_for_unity_root: pathlib.Path | None = None,
    ros2cs_root: pathlib.Path | None = None,
    kit_install_root: pathlib.Path | None = None,
    check_native_loads: bool = False,
) -> PackageResult:
    """Package the asset, and with kit_install_root also the typesupport kit; publish all outputs or none."""
    asset_dir = package_root(asset_dir)
    output_dir = output_dir.resolve()

    if check_required:
        validate_runtime_closure(asset_dir, ros_distro)
    legal_root = (ros2_for_unity_root or source_repo("ros2-for-unity")).resolve()
    legal = legal_files(legal_root)

    output_dir.mkdir(parents=True, exist_ok=True)
    zip_path = output_dir / f"{artifact_basename}.zip"
    sha256_path = output_dir / f"{artifact_basename}.sha256.txt"
    manifest_path = output_dir / f"{artifact_basename}.manifest.json"

    outputs = [zip_path, sha256_path, manifest_path]
    if kit_install_root is not None:
        # The kit moves first, so an interrupted move never leaves a new runtime zip without its kit.
        outputs = [output_dir / name for name in typesupport_kit.artifact_names(ros_distro, platform)] + outputs
    existing = [path for path in outputs if path.exists()] if backup_existing else []
    backup_dir = output_dir / f"backup_{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}" if existing else None
    with tempfile.TemporaryDirectory(dir=output_dir, prefix=".r2fu-package-") as directory:
        staging = pathlib.Path(directory)
        staged_zip = staging / zip_path.name
        write_zip(asset_dir, staged_zip, legal)
        with checked_zip(staged_zip) as (_, members):
            zip_entry_count = len(members)
            forbidden = forbidden_entries(list(members))
            if forbidden:
                raise RuntimeError(
                    f"Forbidden test-fixture files found in the Windows ZIP: {', '.join(forbidden)}"
                )
            if check_required:
                required_entries = [
                    name if name.startswith("StreamingAssets/") else f"{ASSET_ROOT}/{name}"
                    for name in required_files_for_distro(ros_distro)
                ]
                missing = [name for name in required_entries if name not in members or members[name].is_dir()]
                if missing:
                    raise RuntimeError(f"Required files missing from the Windows ZIP: {', '.join(missing)}")
        native_load_check = verify_native_dll_loads(staged_zip) if check_native_loads else None
        digest = sha256_file(staged_zip)
        (staging / sha256_path.name).write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
        write_manifest(
            staging / manifest_path.name,
            asset_dir=asset_dir,
            output_dir=output_dir,
            artifact_name=zip_path.name,
            zip_path=zip_path,
            sha256=digest,
            size_bytes=staged_zip.stat().st_size,
            zip_entry_count=zip_entry_count,
            ros_distro=ros_distro,
            platform=platform,
            backup_dir=backup_dir,
            validation_summary_path=validation_summary_path,
            release_provenance=release_provenance,
            ros2_for_unity_root=ros2_for_unity_root,
            ros2cs_root=ros2cs_root,
            native_load_check=native_load_check,
        )
        if kit_install_root is not None:
            kit_ros2cs_root = (ros2cs_root or source_repo("ros2cs")).resolve()
            typesupport_kit.stage_kit(
                staging,
                install_root=kit_install_root,
                runtime_zip=staged_zip,
                runtime_sha256=digest,
                ros_distro=ros_distro,
                platform=platform,
                release_tag=(release_provenance or {}).get("releaseTag"),
                toolchain=validation_toolchain(validation_summary_path),
                ros2_for_unity_root=legal_root,
                ros2cs_root=kit_ros2cs_root,
                ros2_for_unity=git_info(legal_root),
                ros2cs=git_info(kit_ros2cs_root),
            )
        if backup_dir is not None:
            backup_existing_outputs(existing, backup_dir)
        for path in outputs:
            (staging / path.name).replace(path)
    result = PackageResult(zip_path, sha256_path, manifest_path, digest)
    result.native_load_check = native_load_check
    if kit_install_root is not None:
        result.kit_zip_path = outputs[0]
    return result


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--asset-dir", type=pathlib.Path, default=default_asset_dir())
    parser.add_argument("--output-dir", type=pathlib.Path, default=default_output_dir())
    parser.add_argument("--artifact-basename", default=DEFAULT_ARTIFACT_BASENAME)
    parser.add_argument("--ros-distro", default=DEFAULT_ROS_DISTRO)
    parser.add_argument("--platform", default=DEFAULT_PLATFORM)
    parser.add_argument("--no-backup", action="store_true", help="Overwrite current outputs instead of moving them to backup_<timestamp>.")
    parser.add_argument("--skip-required-check", action="store_true", help="Do not fail when the standard Windows DLL spot-check files are absent.")
    parser.add_argument("--check-native-loads", action="store_true", help="Load every *_native.dll from the staged ZIP in an isolated process before publishing.")
    parser.add_argument("--validation-summary-path", type=pathlib.Path, default=None, help="Optional full validation summary JSON to record in the manifest.")
    parser.add_argument("--r2fu-root", type=pathlib.Path, default=None, help="ros2-for-unity checkout the asset was built from; its LICENSE.AL2, NOTICE and THIRD_PARTY_NOTICES.md go into the zip. Default: the workspace checkout.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    result = package_asset(
        asset_dir=args.asset_dir,
        output_dir=args.output_dir,
        artifact_basename=args.artifact_basename,
        ros_distro=args.ros_distro,
        platform=args.platform,
        backup_existing=not args.no_backup,
        check_required=not args.skip_required_check,
        validation_summary_path=args.validation_summary_path,
        ros2_for_unity_root=args.r2fu_root,
        check_native_loads=args.check_native_loads,
    )
    print(f"ZIP:      {result.zip_path}")
    print(f"SHA256:   {result.sha256}")
    print(f"SHA FILE: {result.sha256_path}")
    print(f"MANIFEST: {result.manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
