#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Stage the typesupport kit that belongs to one R2FU Windows runtime zip.

The kit is the part of the merged ros2cs install prefix that a consumer needs to build C# typesupport for its own
messages. Every gate reads the staged kit zip, so the checked bytes are the published bytes.
"""

from __future__ import annotations

from collections import defaultdict
import datetime as dt
import hashlib
import json
import pathlib
import re
import sys
import uuid
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r2fu_zip import checked_zip, iter_asset_files, member_blocks, package_root, sha256_file, write_entries


PACKAGE_KIND = "typesupport_kit_zip"
SCHEMA_VERSION = 1
MANIFEST_NAME = "kit-manifest.json"
KIT_ROOTS = {"bin", "include", "lib", "share", "ros2cs"}
KIT_ROOT_FILES = (MANIFEST_NAME, "LICENSE.AL2", "NOTICE", "THIRD_PARTY_NOTICES.md")
ROS2CS_LEGAL_FILES = ("LICENSE.AL2", "NOTICE")
LEGAL_ENTRIES = (*KIT_ROOT_FILES[1:], *(f"ros2cs/{name}" for name in ROS2CS_LEGAL_FILES))

RESOURCE_INDEX = "share/ament_index/resource_index"
# rosidl_core_* do not exist on Humble.
SUPPORT_PACKAGES = {
    "ament_cmake_export_assemblies",
    "dotnet_cmake_module",
    "ros2cs_common",
    "rosidl_core_generators",
    "rosidl_core_runtime",
    "rosidl_default_generators",
    "rosidl_default_runtime",
    "rosidl_generator_cs",
}
EXCLUDED_PACKAGES = (
    "ros2cs_abi_test_interfaces",
    "ros2cs_core",
    "ros2cs_examples",
    "ros2cs_native",
    "ros2cs_spin_benchmarks",
    "ros2cs_tests",
    "static_transform_broadcaster_node",
    "tf2",
    "tf2_ros",
)
EXCLUDED_COMPONENT = re.compile(
    rf"(?:{'|'.join(EXCLUDED_PACKAGES)})(?:[-.].*|__.*|_assembly\..*)?|__pycache__|parent_prefix_path|standalone"
    r"|COLCON_IGNORE|.*\.(?:pdb|pyc|pyd)",
    re.IGNORECASE,
)
JUNK_SUFFIXES = {".pdb", ".pyc", ".pyd"}

REQUIRED_FILES = (
    f"{RESOURCE_INDEX}/packages/rosidl_generator_cs",
    # Without this entry the consumer's CMake run succeeds and generates no C#.
    f"{RESOURCE_INDEX}/rosidl_generator_packages/rosidl_generator_cs",
    "lib/rosidl_generator_cs/rosidl_generator_cs",
    "lib/site-packages/rosidl_generator_cs/generate_cs_impl.py",
    "share/rosidl_generator_cs/cmake/register_cs.cmake",
    "share/rosidl_generator_cs/cmake/rosidl_generator_cs_generate_interfaces.cmake",
    *(
        f"share/rosidl_generator_cs/resource/{name}.em"
        for name in (
            "idl.c", "idl.cs", "idl_typesupport.c", "msg.c", "msg.cs", "msg_typesupport.c",
            "srv.c", "srv.cs", "srv_typesupport.c",
        )
    ),
    *(
        f"share/{name}/cmake/{name}Config.cmake"
        for name in (
            "ament_cmake_export_assemblies", "dotnet_cmake_module", "ros2cs_common", "rosidl_generator_cs",
            "builtin_interfaces", "std_msgs", "geometry_msgs", "sensor_msgs",
        )
    ),
    "lib/dotnet/ros2cs_common.dll",
    *(f"lib/dotnet/{name}_assembly.dll" for name in ("builtin_interfaces", "std_msgs", "geometry_msgs", "sensor_msgs")),
)

# A drive path with a real component ("k:\n" inside a generated C++ string is not one),
# or a Windows UNC path (//server/share, \\server\share, or escaped \\\\server\\share),
# skipping URL schemes ("://"), doc comments ("///"), regex tokens ("\\.ep\\"), and UTF-8 hex escapes.
ABSOLUTE_PATH = re.compile(
    rb"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\\\|[\\/])(?:[\w.$%~-]{2,}|[\w.$%~-](?:\\\\|[\\/]))[^\"';<>|\r\n\0]*"
    rb"|(?<![A-Za-z0-9_:/\\])//(?:\?/UNC/)?[A-Za-z0-9][\w.-]*/[\w.$%~-]+[^\"';<>|\r\n\0]*"
    rb"|(?<![A-Za-z0-9_:/\\])(?:\\\\\\\\|\\\\)(?!x[0-9A-Fa-f]{2}(?:\\\\|\\)x[0-9A-Fa-f]{2})"
    rb"(?:\?(?:\\\\|\\)UNC(?:\\\\|\\))?[A-Za-z0-9][\w.-]*(?:\\\\|\\)[\w.$%~-]+[^\"';<>|\r\n\0]*"
)
HUMBLE_PYTHON_EXPORT = re.compile(r"share/(\w+)/cmake/export_\1__rosidl_generator_pyExport\.cmake")


def artifact_names(ros_distro: str, platform: str) -> list[str]:
    basename = f"Ros2ForUnity_{ros_distro}_typesupport_kit_{platform}"
    return [f"{basename}.zip", f"{basename}.sha256.txt", f"{basename}.manifest.json"]


def kit_packages(install_root: pathlib.Path) -> set[str]:
    """Return the generator packages and every message package of the install."""
    messages = {path.name for path in (install_root / RESOURCE_INDEX / "rosidl_interfaces").iterdir()}
    return (messages | SUPPORT_PACKAGES) - set(EXCLUDED_PACKAGES)


def is_kit_file(parts: tuple[str, ...], packages: set[str]) -> bool:
    """Tell whether an install file belongs to one of the kit packages."""
    name = parts[-1]
    if len(parts) < 2 or "__pycache__" in parts or pathlib.PurePath(name).suffix.lower() in JUNK_SUFFIXES:
        return False
    if parts[0] in ("bin", "lib") and len(parts) == 2:
        return any(name.startswith((f"{package}_", f"{package}.")) for package in packages)
    if parts[:2] == ("lib", "dotnet"):
        return any(name.startswith((f"{package}_assembly.", f"{package}.")) for package in packages)
    if parts[:2] == ("lib", "site-packages"):
        return any(parts[2] == package or parts[2].startswith(f"{package}-") for package in packages)
    if parts[:3] == ("share", "ament_index", "resource_index"):
        return parts[3] != "parent_prefix_path" and name in packages
    if parts[:3] == ("share", "colcon-core", "packages"):
        return name in packages
    if parts[0] == "lib":
        return parts[1] == "rosidl_generator_cs"
    return parts[0] in ("include", "share") and parts[1] in packages


def kit_entries(
    install_root: pathlib.Path, ros2_for_unity_root: pathlib.Path, ros2cs_root: pathlib.Path
) -> dict[str, pathlib.Path]:
    packages = kit_packages(install_root)
    entries = {}
    for path in iter_asset_files(install_root):
        relative = path.relative_to(install_root)
        if is_kit_file(relative.parts, packages):
            entries[relative.as_posix()] = path
    legal = {name: ros2_for_unity_root / name for name in KIT_ROOT_FILES[1:]}
    legal.update({f"ros2cs/{name}": ros2cs_root / name for name in ROS2CS_LEGAL_FILES})
    entries.update({name: path for name, path in legal.items() if path.is_file()})
    return entries


def module_mvid(assembly: bytes) -> str:
    """Read the module version id: the first GUID of the ECMA-335 #GUID stream."""
    root = assembly.find(b"BSJB")
    if root < 0:
        raise RuntimeError("ros2cs_common.dll has no CLI metadata.")
    version_length = int.from_bytes(assembly[root + 12:root + 16], "little")
    header = root + 16 + version_length
    stream_count = int.from_bytes(assembly[header + 2:header + 4], "little")
    header += 4
    for _ in range(stream_count):
        offset = int.from_bytes(assembly[header:header + 4], "little")
        end = assembly.index(b"\0", header + 8)
        if assembly[header + 8:end] == b"#GUID":
            return str(uuid.UUID(bytes_le=assembly[root + offset:root + offset + 16]))
        header += 8 + (end - header - 8) // 4 * 4 + 4
    raise RuntimeError("ros2cs_common.dll has no #GUID stream.")


def dll_name(member: str) -> str:
    return member.rsplit("/", 1)[-1].lower()


def runtime_dll_hashes(runtime_zip: pathlib.Path) -> dict[str, dict[str, str]]:
    """Return {dll name: {member: sha256}} for the runtime zip."""
    hashes = defaultdict(dict)
    with checked_zip(runtime_zip) as (archive, members):
        for name, entry in members.items():
            if name.lower().endswith(".dll"):
                digest = hashlib.sha256()
                for block in member_blocks(archive, entry):
                    digest.update(block)
                hashes[dll_name(name)][name] = digest.hexdigest()
    return hashes


def dll_errors(hashes: dict[str, str], runtime: dict[str, dict[str, str]]) -> list[str]:
    """Gate 1: each kit copy of a DLL equals the runtime DLL of that name; only generator_py DLLs are kit-only."""
    copies = defaultdict(dict)
    for name, digest in hashes.items():
        if name.lower().endswith(".dll"):
            copies[dll_name(name)][name] = digest
    errors = []
    for name, members in sorted(copies.items()):
        published = runtime.get(name, {})
        if not published and not name.endswith("__rosidl_generator_py.dll"):
            errors.append(f"DLL is not in the runtime zip: {', '.join(members)}")
        if len({*members.values(), *published.values()}) > 1:
            errors.append(f"DLL copies differ: {', '.join([*members, *(f'runtime {item}' for item in published)])}")
    return errors


def required_file_errors(names: set[str]) -> list[str]:
    """Gate 2: the generator and the base message packages are complete."""
    return [f"Required kit file is missing: {name}" for name in REQUIRED_FILES if name not in names]


def absolute_path_errors(name: str, data: bytes, ros_distro: str, ros2_root: str) -> list[str]:
    """Gate 3: no absolute Windows path in a file whose bytes the runtime zip does not already fix."""
    blobs = [data]
    if name.lower().endswith((".dll", ".lib", ".exe")):
        blobs.append(data.replace(b"\0", b""))
    found = {match.decode("latin-1") for blob in blobs for match in ABSOLUTE_PATH.findall(blob)}
    if ros_distro == "humble" and HUMBLE_PYTHON_EXPORT.fullmatch(name):
        # CMake writes the Python library and the numpy headers of the ROS 2 root into these exports.
        allowed = ros2_root.replace("\\", "/").rstrip("/").lower() + "/.pixi/"
        found = {path for path in found if not re.sub(r"[\\/]+", "/", path).lower().startswith(allowed)}
    return [f"Absolute path in {name}: {path[:160]}" for path in sorted(found)]


def excluded_errors(names: set[str]) -> list[str]:
    """Gate 4: nothing of an excluded package or a build leftover is present."""
    return [
        f"Excluded content in the kit: {name}"
        for name in sorted(names)
        if any(EXCLUDED_COMPONENT.fullmatch(part) for part in name.split("/"))
    ]


def legal_errors(names: set[str]) -> list[str]:
    """Gate 5: the licence and notice files of R2FU and ros2cs are present."""
    return [f"Licence file is missing: {name}" for name in LEGAL_ENTRIES if name not in names]


def verify_kit(
    kit_zip: pathlib.Path,
    runtime_zip: pathlib.Path,
    *,
    ros_distro: str,
    ros2_root: str,
    ignore_paths: frozenset[str] = frozenset(),
) -> tuple[dict[str, str], str]:
    """Run every gate on the staged or published kit; return file hashes and the ros2cs_common module id."""
    runtime = runtime_dll_hashes(runtime_zip)
    hashes, errors, mvid = {}, [], ""
    with checked_zip(kit_zip, KIT_ROOTS, KIT_ROOT_FILES) as (archive, members):
        for name, entry in members.items():
            if name in ignore_paths:
                continue
            data = b"".join(member_blocks(archive, entry))
            hashes[name] = hashlib.sha256(data).hexdigest()
            if not name.lower().endswith(".dll") or dll_name(name) not in runtime:
                errors += absolute_path_errors(name, data, ros_distro, ros2_root)
            if name == "lib/dotnet/ros2cs_common.dll":
                mvid = module_mvid(data)
    names = set(hashes)
    errors = [
        *dll_errors(hashes, runtime), *required_file_errors(names), *errors, *excluded_errors(names), *legal_errors(names),
    ]
    if errors:
        shown = "\n".join(f"  - {error}" for error in errors[:20])
        raise RuntimeError(f"Typesupport kit has {len(errors)} gate failure(s):\n{shown}")
    return hashes, mvid


def stage_kit(
    staging: pathlib.Path,
    *,
    install_root: pathlib.Path,
    runtime_zip: pathlib.Path,
    runtime_sha256: str,
    ros_distro: str,
    platform: str,
    release_tag: str | None,
    toolchain: dict[str, object] | None,
    ros2_for_unity_root: pathlib.Path,
    ros2cs_root: pathlib.Path,
    ros2_for_unity: dict[str, object],
    ros2cs: dict[str, object],
) -> None:
    """Write the kit zip, its SHA-256 file and its manifest into staging, or raise when a gate fails."""
    toolchain = toolchain or {}
    missing = [key for key in ("dotnetSdk", "ros2Root") if not toolchain.get(key)]
    if missing:
        raise RuntimeError(f"The validation summary does not record {', '.join(missing)} for the typesupport kit.")

    zip_path, sha256_path, manifest_path = (staging / name for name in artifact_names(ros_distro, platform))
    entries = kit_entries(package_root(install_root), ros2_for_unity_root, ros2cs_root)
    write_entries(zip_path, entries)
    hashes, mvid = verify_kit(zip_path, runtime_zip, ros_distro=ros_distro, ros2_root=str(toolchain["ros2Root"]))
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "packageKind": PACKAGE_KIND,
        "rosDistro": ros_distro,
        "platform": platform,
        "releaseTag": release_tag,
        "createdAtLocal": dt.datetime.now().astimezone().isoformat(),
        "ros2_for_unity": ros2_for_unity,
        "ros2cs": ros2cs,
        "runtimeZip": {"fileName": runtime_zip.name, "sha256": runtime_sha256},
        "ros2csCommon": {"sha256": hashes["lib/dotnet/ros2cs_common.dll"], "mvid": mvid},
        "toolchain": toolchain,
        "fileCount": len(hashes),
        "files": hashes,
    }
    with zipfile.ZipFile(zip_path, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        archive.writestr(zipfile.ZipInfo(MANIFEST_NAME), json.dumps(manifest, indent=2) + "\n", zipfile.ZIP_DEFLATED, 9)
    with checked_zip(zip_path, KIT_ROOTS, KIT_ROOT_FILES) as (_, members):
        entry_count = len(members)
    digest = sha256_file(zip_path)
    sha256_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    manifest = {
        "artifactName": zip_path.name,
        "sha256": digest,
        "sizeBytes": zip_path.stat().st_size,
        "zipEntryCount": entry_count,
        **manifest,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
