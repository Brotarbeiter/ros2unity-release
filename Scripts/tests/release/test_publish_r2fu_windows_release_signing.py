#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Attestation signing, draft verification, and remote tag tests for the R2FU release publisher."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _publish_release_test_helpers import (  # noqa: E402
    SCRIPT_PATH,
    load_module,
    replace_archive_entry,
    rewrite_archive,
    write_all_artifacts,
    write_passing_verification_ledger,
    write_release_artifact,
)

class PublishR2FUWindowsReleaseSigningTests(unittest.TestCase):
    """Verify OpenSSH attestation, remote tag, and draft asset publication gates."""

    release_tag = "v0.8.0"
    ros2cs_sha = "a" * 40
    ros2_for_unity_sha = "b" * 40

    def setUp(self) -> None:
        import verify_r2fu_windows_native_loads
        patcher = mock.patch.object(
            verify_r2fu_windows_native_loads, "verify_native_dll_loads", return_value={"checked": 1, "failed": 0}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_all_artifacts(self, module, artifact_root: pathlib.Path) -> None:
        write_all_artifacts(
            module, artifact_root,
            release_tag=self.release_tag,
            ros2cs_sha=self.ros2cs_sha,
            ros2_for_unity_sha=self.ros2_for_unity_sha,
        )

    def jazzy_zip(self, artifact_root: pathlib.Path) -> pathlib.Path:
        return artifact_root / "jazzy" / "windows_x86_64" / "Ros2ForUnity_jazzy_standalone_windows_x86_64.zip"

    def test_publication_requires_signed_attestation(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            with mock.patch.object(module, "ensure_remote_tag_exists", autospec=True) as remote_tag, \
                    mock.patch.object(module.subprocess, "run", autospec=True):
                with self.assertRaisesRegex(SystemExit, "requires --attestation"):
                    module.main(["--artifact-root", directory, "--release-tag", self.release_tag])
                remote_tag.assert_not_called()

    def write_signed_release(self, module, root: pathlib.Path):
        artifacts = root / "artifacts"
        self.write_all_artifacts(module, artifacts)
        attestation = root / "release.json"
        args = ["--artifact-root", str(artifacts), "--release-tag", self.release_tag, "--repo", "owner/repo"]
        with mock.patch.object(module.subprocess, "run", side_effect=AssertionError("Expected local attestation")):
            self.assertEqual(module.main([
                *args, "--expected-test-source-commit", "release:fixture|r2fu:fixture", "--write-attestation", str(attestation)
            ]), 0)

        key = root / "builder"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
        subprocess.run([
            "ssh-keygen", "-Y", "sign", "-f", str(key), "-n", "ros2unity-release", str(attestation)
        ], check=True, capture_output=True)
        signers = root / "allowed_signers"
        signers.write_text("r2fu-release-builder " + key.with_suffix(".pub").read_text(encoding="utf-8"),
                           encoding="utf-8")
        return artifacts, attestation, [*args, "--attestation", str(attestation), "--allowed-signers", str(signers)]

    @unittest.skipUnless(
        os.name == "nt" and all(shutil.which(tool) for tool in ("pwsh", "ssh-keygen", "git")),
        "Windows, PowerShell, OpenSSH and Git are required to test signer setup",
    )
    def test_signer_initializes_in_legacy_argument_mode(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            workspace = root / "release builder"
            subprocess.run(["git", "init", "-q", str(workspace)], check=True, capture_output=True)

            artifacts = root / "artifacts"
            self.write_all_artifacts(module, artifacts)
            write_release_artifact(
                module, artifacts, ros_distro="jazzy", platform="ubuntu_wsl2_x86_64",
                release_tag=self.release_tag, ros2cs_sha=self.ros2cs_sha,
                ros2_for_unity_sha=self.ros2_for_unity_sha,
            )
            write_passing_verification_ledger(artifacts, release_tag=self.release_tag, include_jazzy_wsl2=True)
            attestation = root / "release attestation.json"
            args = [
                "--artifact-root", str(artifacts), "--release-tag", self.release_tag,
                "--repo", "owner/repo", "--include-jazzy-wsl2",
            ]
            self.assertEqual(module.main([
                *args, "--expected-test-source-commit", "release:fixture|r2fu:fixture", "--write-attestation", str(attestation)
            ]), 0)

            launcher = root / "run signer.ps1"
            launcher.write_text(
                "param($Signer, $Workspace, $Attestation)\n"
                "$PSNativeCommandArgumentPassing = 'Legacy'\n"
                "$PSNativeCommandUseErrorActionPreference = $false\n"
                "& $Signer -WorkspaceRoot $Workspace -Attestation $Attestation\n",
                encoding="utf-8",
            )
            launcher_args = [
                "pwsh", "-NoProfile", "-NonInteractive", "-File", str(launcher),
                str(SCRIPT_PATH.with_name("Initialize-R2fuReleaseSigner.ps1")),
            ]
            capture = dict(capture_output=True, encoding="utf-8", errors="replace", timeout=45)
            nested = workspace / "nested"
            nested.mkdir()
            rejected = subprocess.run([*launcher_args, str(nested), str(attestation)], **capture)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("Use the release repository root as WorkspaceRoot", rejected.stderr)

            command = [*launcher_args, str(workspace), str(attestation)]
            rejected = subprocess.run(command, **capture)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("OpenSSH/release-builder-key must be ignored by Git", rejected.stderr)
            self.assertFalse((workspace / "OpenSSH").exists())

            (workspace / ".gitignore").write_text("/OpenSSH/*\n", encoding="utf-8")
            completed = subprocess.run(command, **capture)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            signers = workspace / "OpenSSH" / "allowed_signers"
            self.assertEqual(module.main([
                *args, "--attestation", str(attestation), "--allowed-signers", str(signers), "--dry-run",
            ]), 0)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH is required to test signing")
    def test_attestation_covers_the_zip_and_its_sidecars(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifacts, _, signed_args = self.write_signed_release(module, pathlib.Path(directory))
            dry_run = [*signed_args, "--dry-run"]
            self.assertEqual(module.main(dry_run), 0)

            manifest = self.jazzy_zip(artifacts).with_suffix(".manifest.json")
            with manifest.open("a", encoding="utf-8") as output:
                output.write("\n")
            with self.assertRaisesRegex(RuntimeError, "asset digests do not match"):
                module.main(dry_run)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH is required to test signing")
    def test_publication_requires_success_at_each_remote_step(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            artifacts, attestation, args = self.write_signed_release(module, pathlib.Path(directory))
            digests = json.loads(attestation.read_bytes())["assets"]
            assets = [
                {"name": name, "state": "uploaded", "digest": f"sha256:{digest}"} for name, digest in digests.items()
            ]
            draft = {"id": 71, "tag_name": self.release_tag, "draft": True, "assets": assets}
            bad_draft = {**draft, "assets": [{**assets[0], "digest": "sha256:" + "0" * 64}, *assets[1:]]}
            tag_ref = ["gh", "api", f"repos/owner/repo/git/ref/tags/{self.release_tag}"]
            tag_commit = ["gh", "api", f"repos/owner/repo/commits/refs/tags/{self.release_tag}", "--jq", ".sha"]
            list_releases = ["gh", "api", "repos/owner/repo/releases", "--paginate", "--slurp"]
            workflow = {
                "initial tag": (tag_ref, b""),
                "initial source": (tag_commit, self.ros2_for_unity_sha),
                "release absence": (list_releases, b"[[]]"),
                "draft upload": (["gh", "release", "create", self.release_tag], b""),
                "asset verification": (list_releases, json.dumps([[draft]]).encode("utf-8")),
                "final tag": (tag_ref, b""),
                "final source": (tag_commit, self.ros2_for_unity_sha),
                "publication": (["gh", "api", "repos/owner/repo/releases/71", "--method", "PATCH",
                                 "-F", "draft=false"], b""),
            }
            cases = [
                (None, 0, b"", None, ""),
                ("draft upload", 1, b"", subprocess.CalledProcessError, "non-zero exit status 1"),
                ("asset verification", 0, json.dumps([[bad_draft]]).encode("utf-8"),
                 RuntimeError, "GitHub draft assets do not match"),
                ("final source", 0, "c" * 40, RuntimeError, "points at"),
                ("publication", 1, b"", subprocess.CalledProcessError, "non-zero exit status 1"),
            ]
            steps = list(workflow)
            run_process = subprocess.run
            for failed_step, status, failure_output, exception, message in cases:
                with self.subTest(failed_step=failed_step):
                    calls = []

                    def run(command, **kwargs):
                        if command[:3] == ["ssh-keygen", "-Y", "verify"]:
                            return run_process(command, **kwargs)
                        self.assertLess(len(calls), len(steps), command)
                        step = steps[len(calls)]
                        prefix, stdout = workflow[step]
                        self.assertEqual(command[:len(prefix)], prefix)
                        calls.append(step)
                        if step == "draft upload":
                            self.assertIn("--draft", command)
                            self.assertIn("--verify-tag", command)
                            paths = [pathlib.Path(arg) for arg in command if pathlib.Path(arg).name in digests]
                            self.assertEqual(len(paths), len(digests))
                            self.assertTrue(all(not path.is_relative_to(artifacts) for path in paths))
                            self.assertEqual({path.name: module.sha256_file(path) for path in paths}, digests)
                        result = subprocess.CompletedProcess(
                            command,
                            status if step == failed_step else 0,
                            failure_output if step == failed_step else stdout,
                        )
                        if kwargs.get("check"):
                            result.check_returncode()
                        return result

                    with mock.patch.object(module.subprocess, "run", side_effect=run):
                        if exception is None:
                            self.assertEqual(module.main(args), 0)
                            self.assertEqual(calls, steps)
                        else:
                            with self.assertRaisesRegex(exception, message):
                                module.main(args)
                            self.assertEqual(calls, steps[:steps.index(failed_step) + 1])

    def test_draft_asset_gate_checks_github_digests(self):
        module = load_module()
        digest = "a" * 64
        expected = {"artifact.zip": digest}
        asset = {"name": "artifact.zip", "state": "uploaded", "digest": f"sha256:{digest}"}
        release = {"id": 31, "draft": True, "assets": [asset]}
        with mock.patch.object(module, "matching_releases", return_value=[release]):
            self.assertEqual(module.verify_draft_assets("owner/repo", self.release_tag, expected), 31)
            asset["digest"] = None
            with self.assertRaisesRegex(RuntimeError, "GitHub draft assets do not match"):
                module.verify_draft_assets("owner/repo", self.release_tag, expected)


    def test_release_command_uploads_zip_checksums_and_manifests(self):
        module = load_module()

        with tempfile.TemporaryDirectory() as directory:
            artifact_root = pathlib.Path(directory)
            self.write_all_artifacts(module, artifact_root)
            artifacts = module.validate_release_artifacts(artifact_root, self.release_tag)

            self.assertEqual(module.DEFAULT_REPOSITORY, "Brotarbeiter/ros2-for-unity")
            command = module.release_command(
                repo="Brotarbeiter/ros2-for-unity",
                release_tag=self.release_tag,
                artifacts=artifacts,
            )

            self.assertEqual(command[:3], ["gh", "release", "create"])
            self.assertIn("--verify-tag", command)
            self.assertIn("--draft", command)
            self.assertIn(self.release_tag, command)
            self.assertEqual(sum(path.endswith(".zip") for path in command), 6)
            self.assertEqual(sum(path.endswith(".sha256.txt") for path in command), 6)
            self.assertEqual(sum(path.endswith(".manifest.json") for path in command), 6)
            self.assertEqual("--prerelease" in command, module.is_prerelease_tag(self.release_tag))


    def test_wsl2_attestation_and_upload_include_twenty_one_assets(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            artifact_root = root / "assets"
            source = {"ros2cs_sha": "a" * 40, "ros2_for_unity_sha": "b" * 40}
            for ros_distro in ("humble", "jazzy", "lyrical"):
                write_release_artifact(
                    module, artifact_root, ros_distro=ros_distro, release_tag=self.release_tag, **source
                )
            write_release_artifact(
                module, artifact_root, ros_distro="jazzy", platform="ubuntu_wsl2_x86_64",
                release_tag=self.release_tag, **source,
            )
            write_passing_verification_ledger(artifact_root, release_tag=self.release_tag, include_jazzy_wsl2=True)
            attestation_path = root / "attestation.json"
            self.assertEqual(module.main([
                "--include-jazzy-wsl2", "--release-tag", self.release_tag,
                "--artifact-root", str(artifact_root),
                "--expected-test-source-commit", "release:fixture|r2fu:fixture",
                "--write-attestation", str(attestation_path),
            ]), 0)
            digests = json.loads(attestation_path.read_text(encoding="utf-8"))["assets"]
            all_paths = [path for path in artifact_root.glob("*/*/*") if path.is_file()]
            self.assertEqual(len(digests), 21)
            self.assertEqual(digests, {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in all_paths})

            lanes = (*module.WINDOWS_LANES, module.WSL2_LANE)
            artifacts = module.validate_release_artifacts(artifact_root, self.release_tag, lanes)
            command = module.release_command(repo=module.DEFAULT_REPOSITORY, release_tag=self.release_tag, artifacts=artifacts)
            self.assertCountEqual(command[-21:], list(map(str, all_paths)))
            write_release_artifact(
                module, artifact_root, ros_distro="jazzy", platform="ubuntu_wsl2_x86_64",
                release_tag=self.release_tag, ros2cs_sha="c" * 40, ros2_for_unity_sha="b" * 40,
            )
            with self.assertRaisesRegex(RuntimeError, "different ros2cs source SHAs"):
                module.validate_release_artifacts(artifact_root, self.release_tag, lanes)

    def test_suffixed_tags_are_prereleases(self):
        module = load_module()

        self.assertTrue(module.is_prerelease_tag("v1.0.0-rc.1"))
        self.assertFalse(module.is_prerelease_tag("v1.0.0"))

    def test_rejects_tag_that_points_at_another_commit(self):
        module = load_module()
        built_sha = "a" * 40

        def fake_run(stdout_sha):
            return mock.Mock(returncode=0, stdout=stdout_sha + "\n")

        with mock.patch.object(module.subprocess, "run", return_value=fake_run(built_sha)) as run:
            module.ensure_tag_matches_source("owner/repo", "v1.0.0-rc.1", built_sha)
        self.assertEqual(run.call_args.args[0][:3], ["gh", "api", "repos/owner/repo/commits/refs/tags/v1.0.0-rc.1"])

        with mock.patch.object(module.subprocess, "run", return_value=fake_run("b" * 40)):
            with self.assertRaisesRegex(RuntimeError, "points at"):
                module.ensure_tag_matches_source("owner/repo", "v1.0.0-rc.1", built_sha)

    def test_write_attestation_refuses_to_overwrite_existing_file(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            artifacts = root / "artifacts"
            self.write_all_artifacts(module, artifacts)
            attestation = root / "existing.json"
            attestation.write_text("do not overwrite\n", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                module.main([
                    "--artifact-root", str(artifacts),
                    "--release-tag", self.release_tag,
                    "--expected-test-source-commit", "release:fixture|r2fu:fixture",
                    "--write-attestation", str(attestation),
                ])
            self.assertEqual(attestation.read_text(encoding="utf-8"), "do not overwrite\n")

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH is required to test signing")
    def test_verify_attestation_rejects_wrong_principal_and_namespace(self):
        module = load_module()
        for label, principal, namespace in (
            ("principal", "other-signer", "ros2unity-release"),
            ("namespace", "r2fu-release-builder", "other-namespace"),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = pathlib.Path(directory)
                artifacts = root / "artifacts"
                self.write_all_artifacts(module, artifacts)
                attestation = root / "release.json"
                self.assertEqual(module.main([
                    "--artifact-root", str(artifacts),
                    "--release-tag", self.release_tag,
                    "--repo", "owner/repo",
                    "--expected-test-source-commit", "release:fixture|r2fu:fixture",
                    "--write-attestation", str(attestation),
                ]), 0)
                key = root / "builder"
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
                subprocess.run(
                    ["ssh-keygen", "-Y", "sign", "-f", str(key), "-n", namespace, str(attestation)],
                    check=True,
                    capture_output=True,
                )
                signers = root / "allowed_signers"
                signers.write_text(
                    f"{principal} " + key.with_suffix(".pub").read_text(encoding="utf-8"),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(RuntimeError, "signature verification failed"):
                    module.main([
                        "--artifact-root", str(artifacts),
                        "--release-tag", self.release_tag,
                        "--repo", "owner/repo",
                        "--attestation", str(attestation),
                        "--allowed-signers", str(signers),
                        "--dry-run",
                    ])


if __name__ == "__main__":
    unittest.main()
