#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Shell script templates for rebuilding the Jazzy Ubuntu WSL2 artifact zip."""

from __future__ import annotations

import pathlib
import shlex
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r2fu_zip import STREAMING_ASSET_INDEXES  # noqa: E402

# Copies the licence files into the staged asset and zips it. Needs R2FU_WORK and ZIP_PATH; PYTHON3 only
# matters when `zip` is missing. Kept separate so tests can run it on a fixture tree.
PACKAGE_ZIP_SHELL = f"""cd "$R2FU_WORK/install/asset" || exit 3
for resource_index in {" ".join(shlex.quote(name) for name in STREAMING_ASSET_INDEXES)}; do
  if [ ! -f "$resource_index" ]; then
    echo "Missing StreamingAssets resource index: $resource_index" >&2
    exit 3
  fi
done
# The licence, the notice and the third-party notices go into the package, as in create_unity_package.
cp "$R2FU_WORK/LICENSE.AL2" "$R2FU_WORK/NOTICE" "$R2FU_WORK/THIRD_PARTY_NOTICES.md" Ros2ForUnity/ || exit 3
echo "==> package artifact: $ZIP_PATH"
if command -v zip >/dev/null 2>&1; then
  zip -q -r "$ZIP_PATH" Ros2ForUnity StreamingAssets
else
  "${{PYTHON3:-python3}}" -m zipfile -c "$ZIP_PATH" Ros2ForUnity StreamingAssets
fi
"""


# Syncs src/ros2cs to the local commit and, for tagged releases, fetches the exact local release tag
# without force-overwriting any existing tag so metadata_generator.py resolves unpushed local tags.
SYNC_ROS2CS_SHELL = """git -C src/ros2cs fetch --no-tags "file://$ROS2CS_SOURCE" "$ROS2CS_COMMIT"
git -C src/ros2cs checkout --detach "$ROS2CS_COMMIT"
if [ -n "$RELEASE_TAG" ]; then
  git -C src/ros2cs fetch --no-tags "file://$ROS2CS_SOURCE" "refs/tags/$RELEASE_TAG:refs/tags/$RELEASE_TAG"
  TAGGED_ROS2CS_COMMIT="$(git -C src/ros2cs rev-parse --verify "refs/tags/$RELEASE_TAG^{commit}")"
  if [ "$TAGGED_ROS2CS_COMMIT" != "$ROS2CS_COMMIT" ]; then
    echo "Local ros2cs tag '$RELEASE_TAG' resolves to '$TAGGED_ROS2CS_COMMIT', expected '$ROS2CS_COMMIT'" >&2
    exit 3
  fi
  DESCRIBED_ROS2CS_TAG="$(git -C src/ros2cs describe --tags --always)"
  if [ "$DESCRIBED_ROS2CS_TAG" != "$RELEASE_TAG" ]; then
    echo "Expected ros2cs HEAD to describe as '$RELEASE_TAG', got '$DESCRIBED_ROS2CS_TAG'" >&2
    exit 3
  fi
fi
"""


def build_wsl_script(
    *,
    workspace_name: str,
    r2fu_source_wsl: str,
    ros2cs_source_wsl: str,
    r2fu_commit: str,
    ros2cs_commit: str,
    output_dir_wsl: str,
    logs_dir_wsl: str,
    artifact_basename: str,
    parallel_workers: int,
    clean_workspace: bool,
    skip_tests: bool,
    keep_workspace: bool,
    release_tag: str | None = None,
) -> str:
    clean_flag = "1" if clean_workspace else "0"
    skip_tests_flag = "1" if skip_tests else "0"
    keep_workspace_flag = "1" if keep_workspace else "0"
    return f"""#!/usr/bin/env bash
set -euo pipefail

WORKSPACE_NAME={shlex.quote(workspace_name)}
R2FU_SOURCE={shlex.quote(r2fu_source_wsl)}
ROS2CS_SOURCE={shlex.quote(ros2cs_source_wsl)}
R2FU_COMMIT={shlex.quote(r2fu_commit)}
ROS2CS_COMMIT={shlex.quote(ros2cs_commit)}
RELEASE_TAG={shlex.quote(release_tag or "")}
OUTPUT_DIR={shlex.quote(output_dir_wsl)}
LOGS_DIR={shlex.quote(logs_dir_wsl)}
ARTIFACT_BASENAME={shlex.quote(artifact_basename)}
PARALLEL_WORKERS={parallel_workers}
CLEAN_WORKSPACE={clean_flag}
SKIP_TESTS={skip_tests_flag}
KEEP_WORKSPACE={keep_workspace_flag}
WORK_ROOT="$HOME/$WORKSPACE_NAME"
R2FU_WORK="$WORK_ROOT/ros2-for-unity"
export DOTNET_ROOT="${{DOTNET_ROOT:-$HOME/.dotnet}}"
export PATH="$DOTNET_ROOT:$HOME/.local/bin:$PATH"

require_command() {{
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 2
  fi
}}

echo "==> wsl environment check"
echo "WSL_DISTRO_NAME=${{WSL_DISTRO_NAME:-unknown}}"
uname -a
cat /etc/os-release
test -f /opt/ros/jazzy/setup.bash || {{ echo "Missing /opt/ros/jazzy/setup.bash" >&2; exit 2; }}
for cmd in git python3 colcon dotnet patchelf ninja; do
  require_command "$cmd"
done
if ! command -v zip >/dev/null 2>&1; then
  echo "zip not found; python3 -m zipfile fallback will be used"
fi

cleanup_workspace() {{
  local status=$?
  if [ "$KEEP_WORKSPACE" != "1" ]; then
    echo "==> cleanup wsl workspace: $WORK_ROOT"
    case "$WORK_ROOT" in
      "$HOME"/r2fu-*) rm -rf "$WORK_ROOT" ;;
      *)
        echo "Refusing unsafe cleanup target: $WORK_ROOT" >&2
        if [ "$status" -eq 0 ]; then
          exit 2
        fi
        ;;
    esac
  fi
  return "$status"
}}

mkdir -p "$OUTPUT_DIR" "$LOGS_DIR"
if [ "$CLEAN_WORKSPACE" = "1" ]; then
  echo "==> clean wsl workspace: $WORK_ROOT"
  case "$WORK_ROOT" in
    "$HOME"/r2fu-*) rm -rf "$WORK_ROOT" ;;
    *) echo "Refusing unsafe clean target: $WORK_ROOT" >&2; exit 2 ;;
  esac
fi
trap cleanup_workspace EXIT
mkdir -p "$WORK_ROOT"

echo "==> clone ros2-for-unity"
if [ ! -d "$R2FU_WORK/.git" ]; then
  git clone "file://$R2FU_SOURCE" "$R2FU_WORK"
fi
git -C "$R2FU_WORK" fetch --all --tags --prune
git -C "$R2FU_WORK" checkout --detach "$R2FU_COMMIT"
if [ -n "$RELEASE_TAG" ]; then
  TAGGED_R2FU_COMMIT="$(git -C "$R2FU_WORK" rev-parse --verify "refs/tags/$RELEASE_TAG^{{commit}}")"
  if [ "$TAGGED_R2FU_COMMIT" != "$R2FU_COMMIT" ]; then
    echo "Local ros2-for-unity tag '$RELEASE_TAG' resolves to '$TAGGED_R2FU_COMMIT', expected '$R2FU_COMMIT'" >&2
    exit 3
  fi
  DESCRIBED_R2FU_TAG="$(git -C "$R2FU_WORK" describe --tags --always)"
  if [ "$DESCRIBED_R2FU_TAG" != "$RELEASE_TAG" ]; then
    echo "Expected ros2-for-unity HEAD to describe as '$RELEASE_TAG', got '$DESCRIBED_R2FU_TAG'" >&2
    exit 3
  fi
fi

set +u
source /opt/ros/jazzy/setup.bash
set -u
echo "ROS_DISTRO=$ROS_DISTRO"
python3 --version
dotnet --version
patchelf --version

echo "==> pull repositories"
cd "$R2FU_WORK"
./pull_repositories.sh
echo "==> replace src/ros2cs with current local ros2cs commit"
{SYNC_ROS2CS_SHELL}

export ROS2CS_PARALLEL_WORKERS="$PARALLEL_WORKERS"
export ROS2CS_EVENT_HANDLER="${{ROS2CS_EVENT_HANDLER:-console_direct+}}"

echo "==> r2fu standalone build"
BUILD_ARGS=(--standalone --clean-install)
if [ "$SKIP_TESTS" != "1" ]; then
  BUILD_ARGS+=(--with-tests)
fi
./build.sh "${{BUILD_ARGS[@]}}"

if [ "$SKIP_TESTS" != "1" ]; then
  echo "==> ros2cs tests"
  # build.sh builds ros2cs in src/ros2cs with --merge-install; test against that tree.
  (
    cd "$R2FU_WORK/src/ros2cs"
    colcon test --merge-install --build-base build --install-base install --packages-select ros2cs_tests --event-handlers console_direct+
    colcon test-result --test-result-base build --verbose --all
  )
fi

echo "==> linux asset closure"
ASSET="$R2FU_WORK/install/asset/Ros2ForUnity"
LINUX_PLUGINS="$ASSET/Plugins/Linux/x86_64"
test -d "$ASSET"
test -d "$LINUX_PLUGINS"
test -f "$ASSET/metadata_ros2_for_unity.xml"
test -f "$ASSET/Plugins/metadata_ros2cs.xml"
test -f "$ASSET/Plugins/ros2cs_common.dll"
test -f "$ASSET/Plugins/ros2cs_core.dll"

for pattern in "librcl.so*" "librmw_implementation.so*" "librcutils.so*" "libfastrtps.so*" "libfastcdr.so*" "libspdlog.so*"; do
  if ! compgen -G "$LINUX_PLUGINS/$pattern" >/dev/null; then
    echo "Missing required Linux plugin pattern: $pattern" >&2
    exit 3
  fi
done

LDD_LOG="$LOGS_DIR/ldd-linux-x86_64.log"
# This shell has /opt/ros/jazzy sourced, so a plain ldd would resolve missing libraries from the
# underlay. R2FU's closure check runs ldd under env -i with only the plugin directory on the search
# path and rejects dependencies that resolve into /opt or the WSL work root.
CLOSURE_CHECK="$R2FU_WORK/docker/check_native_closure.sh"
if [ ! -f "$CLOSURE_CHECK" ]; then
  echo "Missing $CLOSURE_CHECK; this R2FU commit predates the native closure check." >&2
  exit 3
fi
if ! bash "$CLOSURE_CHECK" "$LINUX_PLUGINS" "$WORK_ROOT" "$LDD_LOG"; then
  echo "Linux native closure is incomplete; see $LDD_LOG" >&2
  exit 3
fi

ZIP_PATH="$OUTPUT_DIR/$ARTIFACT_BASENAME.zip"
SHA_PATH="$OUTPUT_DIR/$ARTIFACT_BASENAME.sha256.txt"
MANIFEST_INPUT="$LOGS_DIR/$ARTIFACT_BASENAME.wsl-summary.json"
rm -f "$ZIP_PATH" "$SHA_PATH" "$MANIFEST_INPUT"
{PACKAGE_ZIP_SHELL}sha256sum "$ZIP_PATH" | sed "s#  .*#  $ARTIFACT_BASENAME.zip#" > "$SHA_PATH"

export ASSET LINUX_PLUGINS MANIFEST_INPUT R2FU_WORK ZIP_PATH LDD_LOG
python3 - <<'PY'
import hashlib
import json
import os
import pathlib
import platform
import subprocess

asset = pathlib.Path(os.environ.get("ASSET", ""))
plugins = pathlib.Path(os.environ.get("LINUX_PLUGINS", ""))
summary_path = pathlib.Path(os.environ["MANIFEST_INPUT"])
r2fu_work = pathlib.Path(os.environ["R2FU_WORK"])
zip_path = pathlib.Path(os.environ["ZIP_PATH"])
ldd_log = pathlib.Path(os.environ["LDD_LOG"])

def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

files = [p for p in asset.rglob("*") if p.is_file()]
native = [p for p in plugins.glob("*") if p.is_file()]
summary = {{
    "wslDistroName": os.environ.get("WSL_DISTRO_NAME"),
    "uname": platform.uname()._asdict(),
    "ubuntuPrettyName": next((line.split("=", 1)[1].strip().strip('"') for line in pathlib.Path("/etc/os-release").read_text().splitlines() if line.startswith("PRETTY_NAME=")), None),
    "rosDistro": os.environ.get("ROS_DISTRO"),
    "assetFileCount": len(files),
    "nativePluginFileCount": len(native),
    "managedPluginFileCount": len([p for p in (asset / "Plugins").glob("*.dll")]),
    "metadataFileCount": len([p for p in asset.rglob("metadata_*.xml")]),
    "runtimeBinaryHashes": {{
        "Plugins/ros2cs_common.dll": hashlib.sha256((asset / "Plugins/ros2cs_common.dll").read_bytes()).hexdigest(),
    }},
    "lddLog": str(ldd_log),
    "lddMissingDependencies": False,
    "zipPath": str(zip_path),
    "r2fu": {{
        "commit": git(r2fu_work, "rev-parse", "HEAD"),
        "shortCommit": git(r2fu_work, "rev-parse", "--short", "HEAD"),
    }},
    "ros2cs": {{
        "commit": git(r2fu_work / "src" / "ros2cs", "rev-parse", "HEAD"),
        "shortCommit": git(r2fu_work / "src" / "ros2cs", "rev-parse", "--short", "HEAD"),
    }},
}}
summary_path.write_text(json.dumps(summary, indent=2) + "\\n", encoding="utf-8")
PY
"""


