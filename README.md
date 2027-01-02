# ros2unity-release

Reproducible release workspace for the Brotarbeiter `ros2cs` and
`ros2-for-unity` forks.

This repository owns the release orchestration layer: workspace scripts, ROS 2
environment launchers, artifact packaging, smoke validation, and evidence notes.
The source repositories remain independent nested checkouts and are intentionally
ignored by this repository.

## Workspace Layout

```text
<workspace>
  Scripts\          release/build/validation orchestration
    rebuild\        one-command rebuild entrypoints
    validate\       Windows validation ladder and asset validators
    env\            ROS 2 environment launchers
    package\        zip packaging implementation
    smoke\          Unity Player and WSL2 smoke helpers
    release\        GitHub release publishing and version bump helpers
    benchmark\      ros2cs spin benchmark A/B helper
    firewall\       Unity firewall rule helper
    tests\          unit tests for the script folders
  docs\releases\    dated release evidence records
  third-party\      local checkouts, listed with versions in third-party\README.md
    ros2cs\         independent git checkout (ignored)
    ros2-for-unity\ independent git checkout (ignored)
    zenoh-c\        licence and crate inventory reference (ignored)
    rclnet\         research reference (ignored)
  artifacts\        generated ZIPs and evidence, see artifacts\README.md (ignored)
  .build\           build/test scratch data (ignored)
  ros2-windows\     local ROS 2 root links (ignored)
```

## Current Policy

- Do not track generated artifacts, build outputs, or nested repository contents.
- Keep `ros2cs` and `ros2-for-unity` commits, PRs, and releases in their own repos.
- Use this repo to make the release process reproducible. It produces three kinds of output:
  - Release artifacts: the Humble, Jazzy and Lyrical Windows ZIPs (each paired
    with its typesupport kit ZIP) and the Jazzy Ubuntu x86_64 ZIP built in
    WSL2. Every ZIP is published with its checksum and manifest.
  - Runtime evidence: Unity Player smoke on Windows and Linux (WSL2).
- Suffixed tags (`-rc.N`) are published as prereleases.

## Release Workflow

Use placeholders consistently throughout a release:

- `<release-tag>`: target annotated tag (for example `vX.Y.Z`; suffixed tags such as `-rc.N` publish as prereleases)
- `<ros2cs-sha>`, `<r2fu-sha>`, `<orchestration-sha>`: exact commits for `ros2cs`, `ros2-for-unity`, and `ros2unity-release`
- `<artifact-root>`: versioned output directory, `.\artifacts\ros2-for-unity\<release-tag>`

Locate previous-release references dynamically rather than relying on hardcoded history:

- Previous baseline tag, local path, and expected Windows ZIP digests: `Scripts\validate\native_inventory_baseline.json`
- Previous evidence layout and command records: `<prev-artifact-root>\evidence\INDEX.md`
- Release-note structure: `gh release view --repo <owner>/<repo>` against each repository's current Latest release
- Detailed CLI flags, recovery steps, and signing setup: [Scripts/README.md](Scripts/README.md) and [OpenSSH/README.md](OpenSSH/README.md)

### 1. Preflight

Before tagging or building, verify the starting state and stop if anything disagrees:

- `ros2cs`, `ros2-for-unity`, and `ros2unity-release` are clean on local `main` and aligned with `origin/main` (fast-forward only if behind).
- `<release-tag>` does not already have a GitHub Release (including drafts) in any of the three repositories.
- If an upstream source repository is already tagged at `<release-tag>`, record its exact commit SHA and never move or re-tag it.
- No other build, test run, or Unity session is using the workspace. Do not clean existing worktrees or `.build` directories indiscriminately.

### 2. Prepare Source Repositories

`Scripts\release\bump_ros2unity_versions.py` updates version references in **both** `ros2cs` and `ros2-for-unity` and requires `--ros2cs-version` and `--r2fu-version`. Run version updates in two stages so the `ros2cs` commit pinned by `ros2-for-unity` already carries its own updated version references. Do **not** push `<release-tag>` to GitHub yet; create the annotated tag locally inside the isolated build checkouts in Section 3 and push that exact tag object only after verification passes and publication is confirmed:

1. Update and merge `ros2cs` version references and all release changes into `ros2cs` `main` using merge commits (never squash a PR whose commit SHA will be pinned). Confirm `ros2cs` `main` CI is green and record `<ros2cs-sha>` (if `<release-tag>` already exists on remote `ros2cs`, record its existing commit SHA and never move or re-tag it).
2. If `ros2-for-unity` version references or `ros2cs.repos` still need updating, preview and apply with all required flags, then merge the resulting `ros2-for-unity` PR via merge commit:

   ```powershell
   python .\Scripts\release\bump_ros2unity_versions.py --ros2cs-version <release-tag> --r2fu-version <release-tag> --ros2cs-sha <ros2cs-sha> --dry-run
   python .\Scripts\release\bump_ros2unity_versions.py --ros2cs-version <release-tag> --r2fu-version <release-tag> --ros2cs-sha <ros2cs-sha>
   ```

3. Confirm `ros2-for-unity` `main` CI is green and `ros2cs.repos` pins `<ros2cs-sha>`. Record `<r2fu-sha>` (if `<release-tag>` already exists on remote `ros2-for-unity`, record its existing commit SHA and never move or re-tag it).

### 3. Build Release ZIPs in an Isolated Snapshot

Keep the canonical checkouts untouched during long builds:

1. Create a detached git worktree of `ros2unity-release` at `<orchestration-sha>` under `.build\` (do not use `git archive`, because `run_release_verification.py` requires an exact git repository root):

   ```powershell
   git worktree add --detach .build\<name> <orchestration-sha>
   ```

   Link `ros2-windows\ros2_{humble,jazzy,lyrical}` and `artifacts\ros2-for-unity` into it via directory junctions (`.gitignore` ignores `/src/`, `/artifacts/*`, and `/ros2-windows/*`, so `git status` stays clean).
2. Place clean independent clones of `ros2cs` (`<ros2cs-sha>`) and `ros2-for-unity` (`<r2fu-sha>`) inside the snapshot (for example `src\ros2cs` and `src\ros2-for-unity`, with `origin` pointing to `https://github.com/Brotarbeiter/<repo>.git`), and point `src\ros2-for-unity\src\ros2cs` to the snapshot's `ros2cs` checkout.
3. Inside those isolated clones only, create **local** annotated tag `<release-tag>` pointing at `<ros2cs-sha>` and `<r2fu-sha>` (do **not** push either tag yet; if `<release-tag>` already exists remotely, check out that exact tag and never recreate or move it):

   ```powershell
   git -C .\src\ros2cs tag -a <release-tag> -m "ros2cs <release-tag>"
   git -C .\src\ros2-for-unity tag -a <release-tag> -m "ROS2 For Unity <release-tag>"
   ```

   Before starting builds, verify:
   - `.\src\ros2cs` `HEAD` and local tag `<release-tag>` resolve to `<ros2cs-sha>`, matching `.\src\ros2-for-unity\ros2cs.repos`.
   - `.\src\ros2-for-unity` `HEAD` and local tag `<release-tag>` resolve to `<r2fu-sha>`.
   - `git status --short` is empty in the `ros2unity-release` worktree, `.\src\ros2cs`, and `.\src\ros2-for-unity`.
4. From the snapshot root, build the three Windows ZIPs **sequentially** (not in parallel) using the distro wrappers so outputs land in the versioned directory:

   ```powershell
   $releaseRoot = ".\artifacts\ros2-for-unity\<release-tag>"
   python .\Scripts\rebuild\rebuild_r2fu_<distro>_windows_zip.py --clean --release-tag <release-tag> --parallel-workers <N> --r2fu-root .\src\ros2-for-unity --ros2cs-root .\src\ros2cs --output-dir "$releaseRoot\<distro>\windows_x86_64"
   ```

   - Use `--parallel-workers 4` for Humble (higher concurrency has caused intermittent build failures) and `8` for Jazzy and Lyrical.
   - Prefer the distro wrappers over `rebuild_r2fu_windows_release_matrix.py` when targeting a versioned release directory, because the matrix script writes to the unversioned default artifact paths.
   - If Humble fails mid-build, keep the first failure log and try building the failing package in isolation (such as `geometry_msgs`) before retrying the full rebuild; if the isolated build also fails, stop and investigate.

5. Build the Jazzy Ubuntu WSL2 ZIP from the same locally tagged checkouts into the same versioned root:

   ```powershell
   python .\Scripts\rebuild\rebuild_r2fu_jazzy_ubuntu_wsl2_zip.py --distro Ubuntu --release-tag <release-tag> --r2fu-root .\src\ros2-for-unity --ros2cs-root .\src\ros2cs --workspace-name r2fu-<release-tag>-jazzy --output-dir "$releaseRoot\jazzy\ubuntu_wsl2_x86_64"
   ```

6. For every build, verify exit code `0`, `0` errors and `0` failures in `ros2cs_tests` and `colcon test-result`, and passing asset sanity checks. Each Windows build also stages and gates `Ros2ForUnity_<distro>_typesupport_kit_windows_x86_64.zip` (plus its `.sha256.txt` and `.manifest.json`) alongside the runtime ZIP; a kit gate failure blocks publishing the runtime ZIP too.

### 4. Sequential Verification

The single source of truth for required release verification checks is
`Scripts\validate\release_verification_matrix.json`, executed sequentially by
`Scripts\validate\run_release_verification.py` (never overlap Unity and ROS runs,
as they share ROS discovery and the Unity licensing client). Pass the release
tag, artifact root, `ros2-for-unity` checkout, and both Unity Editor paths
explicitly, and keep `--scratch-root` inside the workspace/snapshot root:

```powershell
python .\Scripts\validate\run_release_verification.py `
  --release-tag <release-tag> `
  --artifact-root .\artifacts\ros2-for-unity\<release-tag> `
  --r2fu-root .\src\ros2-for-unity `
  --unity-windows-editor <unity-6000.0-exe> `
  --unity-host-editor <unity-6000.3-exe> `
  --previous-linux-zip <prev-jazzy-wsl2-zip> `
  --previous-linux-zip-sha256 <prev-jazzy-wsl2-sha256> `
  --scratch-root .\.build\rv
```

Key guarantees (see [Scripts/README.md](Scripts/README.md#release-verification-matrix) for CLI flags such as `--only`, `--resume`, `--check-only`, `--dry-run`, and `--skip`):

- Every run writes an append-only ledger (`<artifact-root>\evidence\verification-ledger.json`) recording command, exit code, log path, ZIP SHA-256, Unity version, RMW, and test source commit. Prior failures are preserved when recovered.
- `--resume` skips an item only when its latest state is `PASS` and ZIP SHA-256, test source commit, and matrix item definition SHA-256 all match.
- Missing items, failures, hash mismatches, or unexplained skips exit non-zero.
- Test counts distinguish outer ctest results from inner NUnit `passed`, `skipped`, and `inconclusive` counts.
- `UnityTestHost` runs without `-SourceCheckout`, binding checks to the exact packaged ZIP scripts, `link.xml`, and assemblies.
- Scope limits:
  - Domain reload (F-12) is covered on Fast DDS only; **Cyclone DDS domain reload is not covered**.
  - The local `ros2-windows` installation and packaged ZIP libraries share the same ROS 2 build line, so external `echo` and `rclpy` checks prove **same-version interop only**.
- Archive logs, summaries, and `verification-ledger.json` into `<artifact-root>\evidence\` and write `INDEX.md` following the previous release's format, including recovery notes and any justified skips.

### 5. Push Verified Tags, Sign, and Publish

Proceed only after the full verification matrix passes `run_release_verification.py --check-only` (zero missing, failed, dirty, mismatched, or unexplained-skip items) and publication is explicitly confirmed. `publish_r2fu_windows_release.py` re-checks `<artifact-root>\evidence\verification-ledger.json` (or `--verification-results <path>`) both before writing the attestation and before uploading/publishing, alongside its existing OpenSSH signature, remote tag, native load, and kit gates. Run tag push, signing, and publication from the `ros2unity-release` snapshot/checkout at `<orchestration-sha>`:

1. Push the exact same local annotated tag objects created in the isolated build clones (`src\ros2cs` and `src\ros2-for-unity`) to `origin` (never recreate or move a tag that already exists remotely):

   ```powershell
   git -C .\src\ros2cs push origin refs/tags/<release-tag>
   git -C .\src\ros2-for-unity push origin refs/tags/<release-tag>
   ```

   Verify that both remote tags resolve to the exact built commits before generating the attestation:
   - Remote `ros2cs` `<release-tag>` SHA == `<ros2cs-sha>` == `ros2-for-unity\ros2cs.repos` pin
   - Remote `ros2-for-unity` `<release-tag>` SHA == `<r2fu-sha>`

2. Generate and sign the release attestation using the local OpenSSH signer (see [OpenSSH/README.md](OpenSSH/README.md)):

   ```powershell
   $releaseArgs = @("--release-tag", "<release-tag>", "--include-jazzy-wsl2", "--artifact-root", ".\artifacts\ros2-for-unity\<release-tag>")
   python .\Scripts\release\publish_r2fu_windows_release.py @releaseArgs --expected-test-source-commit "release:<orchestration-sha>|r2fu:<r2fu-sha>" --write-attestation .\OpenSSH\release-attestation-<release-tag>.json
   pwsh -NoProfile -File .\Scripts\release\Initialize-R2fuReleaseSigner.ps1 -Attestation .\OpenSSH\release-attestation-<release-tag>.json
   $trustArgs = @("--attestation", ".\OpenSSH\release-attestation-<release-tag>.json", "--allowed-signers", ".\OpenSSH\allowed_signers")
   python .\Scripts\release\publish_r2fu_windows_release.py @releaseArgs @trustArgs --dry-run
   ```

   - `--expected-test-source-commit` uses the ledger format `release:<sha>|r2fu:<sha>` and is signed into the attestation as `verificationTestSourceCommit`.

   - Never overwrite an existing attestation file; pick a new filename if needed. Regenerate and re-sign if any ZIP or sidecar changes.
   - Never print, copy, commit, or place private signing keys in evidence.
3. After `--dry-run` succeeds, run the same command without `--dry-run`. The publisher creates a draft release, verifies all 21 uploaded asset digests (4 runtime ZIPs and 3 Windows typesupport kits, 3 files each; 18 without `--include-jazzy-wsl2`) against the attestation, and publishes only after verification passes (suffixed tags such as `-rc.N` are published with `--prerelease` automatically). If it fails mid-way, follow *Recover a Failed Draft* in [Scripts/README.md](Scripts/README.md#recover-a-failed-draft) and confirm before deleting any draft.
4. Use `gh release edit` on `ros2-for-unity` to set the title (`ROS2 For Unity <release-tag>`) and structured body matching the previous Latest release: the 4 runtime ZIPs, 3 Windows typesupport kits and their SHA-256 digests, actual changes since the previous release (explicitly noting if no new ROS runtime API was added), source commits, verification summary, and scope notes.
5. Create the `ros2cs` GitHub Release on its `<release-tag>` tag (no binary assets; pass `--prerelease` for suffixed tags), noting any post-tag commits on `main` that are intentionally outside the tag.
6. Verify release flags across `ros2cs` and `ros2-for-unity`, and confirm all 21 `ros2-for-unity` asset digests match local SHA-256 values:

   | Flag | Stable release (`vX.Y.Z`) | Prerelease (`-rc.N`) |
   |---|---|---|
   | Draft | `false` | `false` |
   | Prerelease | `false` | `true` |
   | Latest | `true` | `false` |

### 6. Update Inventory Baseline and Tag the Release Repo

For **prereleases (`-rc.N`)**, do not advance the stable `native_inventory_baseline.json` unless explicitly intended; tag `<release-tag>` on `ros2unity-release` and create a prerelease (`Draft=false`, `Prerelease=true`, `Latest=false`).

For **stable releases (`vX.Y.Z`)**:

1. On a new feature branch in `ros2unity-release`, update `Scripts\validate\native_inventory_baseline.json` (tag, `localDir`, and the three Windows ZIP SHA-256 digests) and `artifacts\README.md`.
2. Verify:
   - `python .\Scripts\validate\fetch_r2fu_inventory_baseline.py --ros-distro all` reports `present` locally.
   - Running the fetcher against an empty `--workspace-root` downloads all baseline ZIPs from GitHub with matching SHA-256 digests.
   - `python -m unittest discover -s .\Scripts\tests -t .\Scripts` passes.
3. Open a PR; once all required CI checks and PR reviews pass, merge with a **merge commit**.
4. Create and push annotated tag `<release-tag>` on the merge commit, create the `ros2unity-release` GitHub Release (recording `<orchestration-sha>` used to build the ZIPs), and confirm `Draft=false`, `Prerelease=false`, `Latest=true`.

### Release Hygiene Rules

- Never push directly to `main`, never push to upstream reference repositories, and never modify or re-point existing tags.
- Use merge commits when merging PRs whose commits are pinned or referenced across repositories; delete only temporary feature branches created for the release.
- Never claim build, test, packaging, or smoke success without running the command and checking its exit code and logs.
- At release completion, record a concise summary table covering: the three tag SHAs, the four ZIP paths/SHA-256 digests/entry counts, verification outcomes, links and `Latest` status for all three releases, native inventory diffs relative to the previous baseline, and any unrun checks with reasons.

See [Scripts/README.md](Scripts/README.md) and [OpenSSH/README.md](OpenSSH/README.md) for detailed command options.
