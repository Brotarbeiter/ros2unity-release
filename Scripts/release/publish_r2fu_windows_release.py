#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0
#
# Purpose: Publish release-gated R2FU standalone artifacts.
#
# Modifications by Jianbin Liu:
# - Validates ZIP, checksum, manifest, source provenance, and packaged metadata before upload.
# - Verifies release-critical DLL bytes inside the ZIP against the manifest.
# - Requires the licence, notice and third-party notices inside each ZIP.

"""Publish a provenance-verified Ros2ForUnity GitHub release."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

sys.path[:0] = [
    str(pathlib.Path(__file__).resolve().parents[1]),
    str(pathlib.Path(__file__).resolve().parents[1] / "package"),
    str(pathlib.Path(__file__).resolve().parents[1] / "validate"),
]
from r2fu_zip import (
    MAX_ARCHIVE_BYTES, checked_zip, file_blocks, member_blocks, read_metadata, require_streaming_asset_indexes,
)
from verify_r2fu_windows_native_loads import verify_native_dll_loads
from _verification_ledger import DEFAULT_LEDGER_FILENAME, verify_ledger_for_release



if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _release_kit_validation import (  # noqa: E402
    kit_artifact_paths,
    kit_file_limit,
    validate_kit_artifact,
)
from _release_validation import (  # noqa: E402
    ARCHIVE_ROOT,
    ATTESTATION_NAMESPACE,
    ATTESTATION_SIGNER,
    DEFAULT_PLATFORM,
    DEFAULT_REPOSITORY,
    MAX_SIDECAR_BYTES,
    R2FU_METADATA_PATH,
    RELEASE_TAG_RE,
    REPOSITORY_RE,
    REQUIRED_LEGAL_FILES,
    REQUIRED_ROS_DISTROS,
    REQUIRED_RUNTIME_BINARY_HASHES,
    ROS2CS_METADATA_PATHS,
    RUNTIME_BINARY_HASHES_KEY,
    ReleaseArtifact,
    SHA256_RE,
    SOURCE_SHA_RE,
    WINDOWS_LANES,
    WSL2_LANE,
    WSL2_PLATFORM,
    artifact_basename,
    artifact_paths,
    default_artifact_root,
    read_archive_metadata,
    read_manifest,
    read_sha256_sidecar,
    read_small_file,
    require_mapping,
    require_runtime_binary_hashes,
    require_text,
    ros2cs_metadata_paths,
    sha256_file,
    validate_archive_binary_hashes,
    validate_archive_legal_files,
    validate_archive_metadata,
    workspace_root,
)

def validate_release_artifact(
    artifact_root: pathlib.Path,
    ros_distro: str,
    release_tag: str,
    *,
    platform: str = DEFAULT_PLATFORM,
) -> ReleaseArtifact:
    """Validate one ZIP, sidecar, manifest, and embedded metadata before upload."""
    zip_path, sha256_path, manifest_path = artifact_paths(artifact_root, ros_distro, platform)
    missing = [str(path) for path in (zip_path, sha256_path, manifest_path) if not path.is_file()]
    if missing:
        raise RuntimeError("Release artifact is missing required file(s):\n" + "\n".join(f"  - {path}" for path in missing))

    digest = sha256_file(zip_path)
    sidecar_digest = read_sha256_sidecar(sha256_path)
    if sidecar_digest != digest:
        raise RuntimeError(f"SHA256 sidecar mismatch for '{zip_path}': expected '{digest}', found '{sidecar_digest}'.")

    manifest = read_manifest(manifest_path)
    if require_text(manifest, "artifactName", str(manifest_path)) != zip_path.name:
        raise RuntimeError(f"Manifest '{manifest_path}' does not identify '{zip_path.name}'.")
    if require_text(manifest, "rosDistro", str(manifest_path)) != ros_distro:
        raise RuntimeError(f"Manifest '{manifest_path}' does not identify ROS distro '{ros_distro}'.")
    if require_text(manifest, "sha256", str(manifest_path)) != digest:
        raise RuntimeError(f"Manifest '{manifest_path}' SHA256 does not match '{zip_path}'.")
    if platform == WSL2_PLATFORM and require_text(manifest, "platform", str(manifest_path)) != platform:
        raise RuntimeError(f"Manifest '{manifest_path}' does not identify platform '{platform}'.")
    runtime_binary_hashes = require_runtime_binary_hashes(manifest, str(manifest_path))
    toolchain = (
        require_mapping(manifest, "toolchain", str(manifest_path))
        if platform == DEFAULT_PLATFORM
        else manifest.get("toolchain") if isinstance(manifest.get("toolchain"), dict) else None
    )

    release_value = manifest.get("release")
    if not isinstance(release_value, dict):
        raise RuntimeError(f"Manifest '{manifest_path}' is missing release provenance.")
    release = release_value
    if require_text(release, "releaseTag", str(manifest_path)) != release_tag:
        raise RuntimeError(f"Manifest '{manifest_path}' does not identify release tag '{release_tag}'.")
    ros2cs_sha = require_text(release, "ros2csSha", str(manifest_path))
    ros2_for_unity_sha = require_text(release, "ros2ForUnitySha", str(manifest_path))
    if not SOURCE_SHA_RE.fullmatch(ros2cs_sha) or not SOURCE_SHA_RE.fullmatch(ros2_for_unity_sha):
        raise RuntimeError(f"Manifest '{manifest_path}' contains an invalid release source SHA.")
    if require_text(release, "ros2csReposPin", str(manifest_path)) != ros2cs_sha:
        raise RuntimeError(f"Manifest '{manifest_path}' ros2cs pin does not match its ros2cs source SHA.")

    metadata = require_mapping(release, "metadata", str(manifest_path))
    # The rebuild gate stores the per-artifact distro inside metadata provenance.
    if require_text(metadata, "releaseTag", str(manifest_path)) != release_tag:
        raise RuntimeError(f"Manifest '{manifest_path}' metadata provenance has the wrong release tag.")
    if require_text(metadata, "rosDistro", str(manifest_path)) != ros_distro:
        raise RuntimeError(f"Manifest '{manifest_path}' metadata provenance has the wrong ROS distro.")

    try:
        with checked_zip(zip_path) as (archive, members):
            if platform == WSL2_PLATFORM:
                require_streaming_asset_indexes(members)
            validate_archive_metadata(
                archive, members,
                ros_distro=ros_distro,
                release_tag=release_tag,
                ros2cs_sha=ros2cs_sha,
                ros2_for_unity_sha=ros2_for_unity_sha,
                platform=platform,
            )
            validate_archive_binary_hashes(archive, members, runtime_binary_hashes)
            validate_archive_legal_files(members)
    except (OSError, zipfile.BadZipFile) as error:
        raise RuntimeError(f"Cannot read release ZIP '{zip_path}': {error}") from error
    if platform == DEFAULT_PLATFORM:
        verify_native_dll_loads(zip_path)
    return ReleaseArtifact(
        ros_distro,
        zip_path,
        sha256_path,
        manifest_path,
        ros2cs_sha,
        ros2_for_unity_sha,
        sha256=digest,
        ros2cs_common_sha256=runtime_binary_hashes["Plugins/ros2cs_common.dll"],
        toolchain=toolchain,
    )


def validate_release_artifacts(
    artifact_root: pathlib.Path, release_tag: str, lanes: tuple[tuple[str, str], ...] = WINDOWS_LANES
) -> list[ReleaseArtifact]:
    """Validate the required release set, matching Windows typesupport kits, and one shared source pair."""
    artifacts = [
        validate_release_artifact(artifact_root, ros_distro, release_tag, platform=platform)
        for ros_distro, platform in lanes
    ]
    ros2cs_shas = {artifact.ros2cs_sha for artifact in artifacts}
    if len(ros2cs_shas) != 1:
        raise RuntimeError("Release artifacts use different ros2cs source SHAs.")
    r2fu_shas = {artifact.ros2_for_unity_sha for artifact in artifacts}
    if len(r2fu_shas) != 1:
        raise RuntimeError("Release artifacts use different ros2-for-unity source SHAs.")
    paired = []
    for artifact, (_, platform) in zip(artifacts, lanes):
        if platform == DEFAULT_PLATFORM:
            kit = validate_kit_artifact(artifact_root, artifact, release_tag, platform=platform)
            artifact = replace(artifact, kit=kit)
        paired.append(artifact)
    return paired


def snapshot_artifacts(
    source: pathlib.Path, snapshot: pathlib.Path, lanes: tuple[tuple[str, str], ...] = WINDOWS_LANES
) -> dict[str, str]:
    digests = {}
    for distro, platform in lanes:
        entries = [(path, MAX_ARCHIVE_BYTES if path.suffix == ".zip" else MAX_SIDECAR_BYTES)
                   for path in artifact_paths(source, distro, platform)]
        if platform == DEFAULT_PLATFORM:
            entries.extend((path, kit_file_limit(path)) for path in kit_artifact_paths(source, distro, platform))
        for path, limit in entries:
            destination = snapshot / path.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with destination.open("xb") as output:
                for chunk in file_blocks(path, limit):
                    digest.update(chunk)
                    output.write(chunk)
            digests[path.name] = digest.hexdigest()
    return digests


def verify_attestation(args: argparse.Namespace, snapshot: pathlib.Path) -> dict[str, object]:
    artifact_root = args.artifact_root.resolve()
    allowed_signers = args.allowed_signers.resolve(strict=True)
    if args.allowed_signers.absolute().is_relative_to(artifact_root) or allowed_signers.is_relative_to(artifact_root):
        raise RuntimeError("The trusted allowed-signers file must be outside the artifact root.")
    payload = read_small_file(args.attestation)
    trusted_signers = snapshot / "allowed_signers"
    trusted_signers.write_bytes(read_small_file(allowed_signers))
    signature = snapshot / "attestation.sig"
    signature.write_bytes(read_small_file(args.attestation.with_name(args.attestation.name + ".sig")))
    result = subprocess.run(
        [
            "ssh-keygen", "-Y", "verify", "-f", str(trusted_signers),
            "-I", ATTESTATION_SIGNER, "-n", ATTESTATION_NAMESPACE, "-s", str(signature),
        ],
        input=payload, capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError("Release attestation signature verification failed.")
    attestation = json.loads(payload)
    if not isinstance(attestation, dict):
        raise RuntimeError("Release attestation must contain a JSON object.")
    if attestation.get("repository") != args.repo or attestation.get("releaseTag") != args.release_tag:
        raise RuntimeError("Signed attestation does not identify this repository and release tag.")
    return attestation


def release_command(*, repo: str, release_tag: str, artifacts: list[ReleaseArtifact]) -> list[str]:
    """Build the explicit gh command that uploads every verified release asset and Windows typesupport kit."""
    notes = "Windows standalone release and typesupport kits for ROS 2 Humble, Jazzy, and Lyrical.\n"
    if any(artifact.zip_path.parent.name == WSL2_PLATFORM for artifact in artifacts):
        notes += "Ubuntu x86_64 standalone for Jazzy, built and validated in WSL2.\n"
    notes += "\nThe release assets were verified against a signed build attestation."
    command = [
        "gh",
        "release",
        "create",
        release_tag,
        # Fail instead of creating a new tag if the checked tag disappeared before upload.
        "--verify-tag",
        "--draft",
        "--repo",
        repo,
        "--title",
        f"Ros2ForUnity {release_tag}",
        "--notes",
        notes,
    ]
    if is_prerelease_tag(release_tag):
        command.append("--prerelease")
    for artifact in artifacts:
        command.extend([str(artifact.zip_path), str(artifact.sha256_path), str(artifact.manifest_path)])
        if artifact.kit is not None:
            command.extend([str(artifact.kit.zip_path), str(artifact.kit.sha256_path), str(artifact.kit.manifest_path)])
    return command


def is_prerelease_tag(release_tag: str) -> bool:
    """Treat suffixed tags such as v1.0.0-rc.1 as prereleases so they never become the latest release."""
    return "-" in release_tag


def ensure_tag_matches_source(repo: str, release_tag: str, ros2_for_unity_sha: str) -> None:
    """Refuse publication when the remote tag does not point at the commit the artifacts were built from."""
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/commits/refs/tags/{release_tag}", "--jq", ".sha"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    tag_sha = result.stdout.strip()
    if result.returncode != 0 or not SOURCE_SHA_RE.fullmatch(tag_sha):
        raise RuntimeError(f"Cannot resolve remote tag '{release_tag}' in '{repo}'.")
    if tag_sha != ros2_for_unity_sha:
        raise RuntimeError(
            f"Remote tag '{release_tag}' points at {tag_sha}, but the artifacts were built from {ros2_for_unity_sha}."
        )


def ensure_remote_tag_exists(repo: str, release_tag: str) -> None:
    """Refuse publication when GitHub does not already expose the requested release tag."""
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/git/ref/tags/{release_tag}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Remote tag '{release_tag}' does not exist in '{repo}'.")


def matching_releases(repo: str, release_tag: str) -> list[dict]:
    result = subprocess.run(
        ["gh", "api", f"repos/{repo}/releases", "--paginate", "--slurp"],
        capture_output=True, check=True,
    )
    return [
        release for page in json.loads(result.stdout) for release in page
        if release["tag_name"] == release_tag
    ]


def ensure_release_absent(repo: str, release_tag: str) -> None:
    """Prevent an accidental overwrite or duplicate release upload."""
    if matching_releases(repo, release_tag):
        raise RuntimeError(f"Release '{release_tag}' already exists in '{repo}'.")


def verify_draft_assets(repo: str, release_tag: str, digests: dict[str, str]) -> int:
    releases = matching_releases(repo, release_tag)
    if len(releases) != 1 or releases[0]["draft"] is not True:
        raise RuntimeError(f"Expected one draft release for '{release_tag}' in '{repo}'.")
    release = releases[0]
    assets = release["assets"]
    uploaded = {asset["name"]: asset.get("digest") for asset in assets if asset["state"] == "uploaded"}
    expected = {name: f"sha256:{digest}" for name, digest in digests.items()}
    if len(assets) != len(expected) or uploaded != expected:
        raise RuntimeError(f"GitHub draft assets do not match the signed attestation for '{release_tag}'.")
    return release["id"]


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse publisher arguments without accepting an implicit release version."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-tag", required=True, help="Existing R2FU tag to publish, for example v0.8.0.")
    parser.add_argument("--artifact-root", type=pathlib.Path, default=default_artifact_root())
    parser.add_argument("--repo", default=DEFAULT_REPOSITORY)
    parser.add_argument("--include-jazzy-wsl2", action="store_true", help="Include the gated Jazzy Ubuntu ZIP and sidecars.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Verify the signed release locally without upload.")
    mode.add_argument("--write-attestation", type=pathlib.Path, help="Write an unsigned build attestation on the trusted builder.")
    parser.add_argument("--attestation", type=pathlib.Path, help="Build attestation with a detached .sig file.")
    parser.add_argument("--allowed-signers", type=pathlib.Path, help="Trusted OpenSSH allowed-signers file.")
    parser.add_argument(
        "--verification-results",
        type=pathlib.Path,
        default=None,
        help="Verification ledger JSON produced by run_release_verification.py "
        f"(defaults to <artifact-root>/evidence/{DEFAULT_LEDGER_FILENAME}).",
    )
    parser.add_argument(
        "--expected-test-source-commit",
        default=None,
        help="Exact clean testSourceCommit (format: release:<sha>|r2fu:<sha>) required with "
        "--write-attestation and signed into the attestation as verificationTestSourceCommit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Validate artifacts first, then create one GitHub release with all selected assets."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not RELEASE_TAG_RE.fullmatch(args.release_tag):
        raise SystemExit(f"Invalid --release-tag: {args.release_tag}")
    if not REPOSITORY_RE.fullmatch(args.repo):
        raise SystemExit("--repo must have the form owner/repository.")
    if args.write_attestation:
        if args.attestation or args.allowed_signers:
            raise SystemExit("--write-attestation is a separate build-side operation.")
        if not (args.expected_test_source_commit or "").strip():
            raise SystemExit("--write-attestation requires --expected-test-source-commit.")
    elif not args.attestation or not args.allowed_signers:
        raise SystemExit("Publication requires --attestation and --allowed-signers.")

    private_root = pathlib.Path.home().resolve()
    if private_root.is_relative_to(args.artifact_root.resolve()):
        raise RuntimeError("The publisher's private home directory must be outside the artifact root.")
    lanes = (*WINDOWS_LANES, WSL2_LANE) if args.include_jazzy_wsl2 else WINDOWS_LANES
    with tempfile.TemporaryDirectory(dir=private_root, prefix=".r2fu-release-") as directory:
        snapshot = pathlib.Path(directory)
        signed = None if args.write_attestation else verify_attestation(args, snapshot)
        if args.write_attestation:
            expected_test_commit = args.expected_test_source_commit.strip()
        else:
            expected_test_commit = require_text(signed, "verificationTestSourceCommit", str(args.attestation))
            if args.expected_test_source_commit and args.expected_test_source_commit.strip() != expected_test_commit:
                raise RuntimeError(
                    "--expected-test-source-commit does not match signed attestation verificationTestSourceCommit."
                )
        digests = snapshot_artifacts(args.artifact_root, snapshot, lanes)
        if signed is not None and signed.get("assets") != digests:
            raise RuntimeError("Snapshot asset digests do not match the signed attestation.")
        artifacts = validate_release_artifacts(snapshot, args.release_tag, lanes)
        verification_path = args.verification_results or (args.artifact_root / "evidence" / DEFAULT_LEDGER_FILENAME)
        verify_ledger_for_release(
            ledger_path=verification_path,
            artifact_root=snapshot,
            release_tag=args.release_tag,
            include_jazzy_wsl2=args.include_jazzy_wsl2,
            asset_digests_by_name=digests,
            expected_test_source_commit=expected_test_commit,
            require_clean_test_source=True,
        )
        attestation = {
            "repository": args.repo,
            "releaseTag": args.release_tag,
            "ros2csSha": artifacts[0].ros2cs_sha,
            "ros2ForUnitySha": artifacts[0].ros2_for_unity_sha,
            "verificationTestSourceCommit": expected_test_commit,
            "assets": digests,
        }
        if args.write_attestation:
            with args.write_attestation.open("x", encoding="utf-8", newline="\n") as output:
                json.dump(attestation, output, indent=2)
                output.write("\n")
            return 0
        if signed != attestation:
            raise RuntimeError("Snapshot source provenance does not match the signed attestation.")
        print(f"Signed release artifact gate passed for {args.release_tag}.")
        if args.dry_run:
            return 0

        ensure_remote_tag_exists(args.repo, args.release_tag)
        ensure_tag_matches_source(args.repo, args.release_tag, artifacts[0].ros2_for_unity_sha)
        ensure_release_absent(args.repo, args.release_tag)
        subprocess.run(release_command(repo=args.repo, release_tag=args.release_tag, artifacts=artifacts), check=True)
        draft_id = verify_draft_assets(args.repo, args.release_tag, digests)
        ensure_remote_tag_exists(args.repo, args.release_tag)
        ensure_tag_matches_source(args.repo, args.release_tag, artifacts[0].ros2_for_unity_sha)
        subprocess.run(
            ["gh", "api", f"repos/{args.repo}/releases/{draft_id}", "--method", "PATCH", "-F", "draft=false",
             "--jq", ".html_url"],
            check=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
