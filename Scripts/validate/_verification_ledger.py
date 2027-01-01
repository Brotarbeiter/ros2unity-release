#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Matrix loading, append-only ledger tracking, NUnit counts, and release gate checks."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
import xml.etree.ElementTree as ET

DEFAULT_MATRIX_PATH = pathlib.Path(__file__).resolve().parent / "release_verification_matrix.json"
DEFAULT_LEDGER_FILENAME = "verification-ledger.json"
REQUIRED_ITEM_FIELDS = ("id", "kind", "platform", "distro", "rmw", "backend", "unityVersion", "zipRelativePath")
VALID_STATUSES = ("PASS", "FAIL", "SKIP")
_VSTEST_SKIP_LINE_RE = re.compile(r"^\s*(?:Skipped|Übersprungen)\s+(\S+)", re.MULTILINE)
_VSTEST_SUMMARY_EN_RE = re.compile(
    r"Failed:\s*(\d+),\s*Passed:\s*(\d+),\s*Skipped:\s*(\d+),\s*Total:\s*(\d+)"
)
_VSTEST_SUMMARY_DE_RE = re.compile(
    r"Fehler:\s*(\d+),\s*erfolgreich:\s*(\d+),\s*übersprungen:\s*(\d+),\s*gesamt:\s*(\d+)"
)


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat()


def load_matrix(path: pathlib.Path = DEFAULT_MATRIX_PATH) -> list[dict[str, object]]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), list) or not data["items"]:
        raise ValueError(f"Verification matrix '{path}' must contain a non-empty 'items' list.")
    seen: set[str] = set()
    items: list[dict[str, object]] = []
    for raw in data["items"]:
        if not isinstance(raw, dict):
            raise ValueError(f"Matrix entry in '{path}' must be an object.")
        missing = [field for field in REQUIRED_ITEM_FIELDS if field not in raw]
        if missing:
            raise ValueError(f"Matrix entry {raw.get('id')!r} missing field(s): {', '.join(missing)}")
        item_id = raw["id"]
        if not isinstance(item_id, str) or not item_id:
            raise ValueError(f"Matrix entry id must be a non-empty string: {item_id!r}")
        if item_id in seen:
            raise ValueError(f"Duplicate matrix entry id: {item_id}")
        seen.add(item_id)
        items.append(raw)
    return items


def sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def item_definition_sha256(item: dict[str, object]) -> str:
    """Return a stable SHA-256 digest of a matrix item's canonical definition."""
    canonical = json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def empty_ledger(release_tag: str, matrix_path: pathlib.Path) -> dict[str, object]:
    return {
        "schemaVersion": 1,
        "releaseTag": release_tag,
        "matrixPath": str(matrix_path),
        "updatedAt": now_iso(),
        "items": {},
    }


def load_ledger(path: pathlib.Path, *, release_tag: str | None = None, matrix_path: pathlib.Path = DEFAULT_MATRIX_PATH) -> dict[str, object]:
    if not path.is_file():
        return empty_ledger(release_tag or "", matrix_path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        raise ValueError(f"Verification ledger '{path}' must contain an 'items' object.")
    return data


def save_ledger(path: pathlib.Path, ledger: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger["updatedAt"] = now_iso()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def record_attempt(ledger: dict[str, object], item_id: str, attempt: dict[str, object]) -> None:
    """Append one attempt record without overwriting prior failures or recovery history."""
    status = attempt.get("status")
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid attempt status for '{item_id}': {status!r}")
    if status == "SKIP" and not str(attempt.get("skipReason") or "").strip():
        raise ValueError(f"SKIP attempt for '{item_id}' requires a non-empty skipReason.")
    items = ledger.setdefault("items", {})
    entry = items.get(item_id)
    if not isinstance(entry, dict):
        entry = {"attempts": []}
        items[item_id] = entry
    attempts = entry.setdefault("attempts", [])
    if not isinstance(attempts, list):
        raise ValueError(f"Ledger entry '{item_id}' attempts must be a list.")
    # Preserve prior failure visibility when a subsequent attempt recovers it.
    prior_failures = [a for a in attempts if a.get("status") == "FAIL"]
    if status == "PASS" and prior_failures and not attempt.get("recoveryNote"):
        attempt = {
            **attempt,
            "recoveryNote": f"Recovered after {len(prior_failures)} prior failed attempt(s); see earlier attempts.",
        }
    attempts.append(attempt)
    entry["status"] = status
    entry["zipSha256"] = attempt.get("zipSha256")
    entry["itemDefinitionSha256"] = attempt.get("itemDefinitionSha256")
    entry["testSourceCommit"] = attempt.get("testSourceCommit")
    entry["unityVersion"] = attempt.get("unityVersion")
    entry["rmw"] = attempt.get("rmw")
    entry["skipReason"] = attempt.get("skipReason") if status == "SKIP" else None
    entry["updatedAt"] = attempt.get("finishedAt") or now_iso()


def can_resume_item(
    ledger: dict[str, object],
    item_id: str,
    *,
    expected_zip_sha256: str,
    expected_test_source_commit: str,
    expected_item_def_sha256: str | None = None,
    expected_unity_version: str | None = None,
) -> bool:
    """Resume skips an item only when PASS matches ZIP, test commit, matrix def, and Unity version."""
    entry = ledger.get("items", {}).get(item_id)
    if not isinstance(entry, dict) or entry.get("status") != "PASS":
        return False
    if expected_item_def_sha256 is not None:
        if str(entry.get("itemDefinitionSha256") or "").lower() != expected_item_def_sha256.lower():
            return False
    if expected_unity_version is not None:
        if str(entry.get("unityVersion") or "") != expected_unity_version:
            return False
    attempts = entry.get("attempts")
    if isinstance(attempts, list) and attempts:
        last = attempts[-1]
        if not isinstance(last, dict) or last.get("status") != "PASS" or last.get("exitCode") not in (0, None):
            return False
    return (
        str(entry.get("zipSha256") or "").lower() == expected_zip_sha256.lower()
        and str(entry.get("testSourceCommit") or "") == expected_test_source_commit
    )


def _is_dirty_or_unknown_commit(commit: str) -> bool:
    return not commit or "-dirty-" in commit or "unknown" in commit


def _check_last_attempt(
    item_id: str,
    entry: dict[str, object],
    *,
    status: str,
    expected_sha: str,
    expected_def_sha: str,
    expected_unity: str | None,
    expected_test_commit: str | None,
) -> list[str]:
    problems: list[str] = []
    attempts = entry.get("attempts")
    if not isinstance(attempts, list) or not attempts or not isinstance(attempts[-1], dict):
        return [f"{item_id}: missing or invalid attempts history."]
    last = attempts[-1]
    if last.get("status") != status:
        problems.append(f"{item_id}: summary status '{status}' disagrees with last attempt '{last.get('status')}'.")
    if str(last.get("zipSha256") or "").lower() != expected_sha.lower():
        problems.append(f"{item_id}: last attempt ZIP SHA-256 mismatch.")
    if str(last.get("itemDefinitionSha256") or "").lower() != expected_def_sha:
        problems.append(f"{item_id}: last attempt matrix item definition mismatch.")
    if status == "SKIP":
        if not str(last.get("skipReason") or "").strip():
            problems.append(f"{item_id}: last SKIP attempt has no reason.")
        return problems
    if last.get("exitCode") != 0:
        problems.append(f"{item_id}: last PASS attempt exitCode is {last.get('exitCode')!r}, expected 0.")
    if expected_unity is not None and str(last.get("unityVersion") or "") != expected_unity:
        problems.append(f"{item_id}: last attempt Unity version '{last.get('unityVersion')}' != '{expected_unity}'.")
    last_commit = str(last.get("testSourceCommit") or "")
    entry_commit = str(entry.get("testSourceCommit") or "")
    if last_commit != entry_commit:
        problems.append(f"{item_id}: summary testSourceCommit disagrees with last attempt.")
    if expected_test_commit is not None and last_commit != expected_test_commit:
        problems.append(f"{item_id}: last attempt testSourceCommit mismatch.")
    return problems


def verify_ledger(
    *,
    ledger: dict[str, object],
    matrix_items: list[dict[str, object]],
    expected_digests_by_zip: dict[str, str],
    release_tag: str | None = None,
    platforms: set[str] | None = None,
    expected_test_source_commit: str | None = None,
    require_clean_test_source: bool = False,
) -> list[str]:
    """Return human-readable problems; an empty list means every required item passed or was justified."""
    problems: list[str] = []
    if release_tag and ledger.get("releaseTag") and ledger.get("releaseTag") != release_tag:
        problems.append(
            f"Ledger releaseTag '{ledger.get('releaseTag')}' does not match expected '{release_tag}'."
        )
    entries = ledger.get("items", {})
    if not isinstance(entries, dict):
        return ["Ledger 'items' field is missing or not an object."]
    for item in matrix_items:
        if platforms is not None and item["platform"] not in platforms:
            continue
        item_id = str(item["id"])
        rel_zip = str(item["zipRelativePath"]).replace("\\", "/")
        expected_sha = expected_digests_by_zip.get(rel_zip)
        if not expected_sha:
            problems.append(f"{item_id}: missing expected artifact SHA-256 for '{rel_zip}'.")
            continue
        entry = entries.get(item_id)
        if not isinstance(entry, dict):
            problems.append(f"{item_id}: missing verification result.")
            continue
        status = entry.get("status")
        if status == "FAIL":
            problems.append(f"{item_id}: recorded status is FAIL.")
            continue
        expected_def_sha = item_definition_sha256(item)
        recorded_def_sha = str(entry.get("itemDefinitionSha256") or "").lower()
        expected_unity = str(item["unityVersion"]) if item.get("unityVersion") is not None else None
        if status == "SKIP":
            reason = str(entry.get("skipReason") or "").strip()
            if not reason:
                problems.append(f"{item_id}: SKIP entry has no reason.")
                continue
            recorded_sha = str(entry.get("zipSha256") or "").lower()
            if recorded_sha != expected_sha.lower():
                problems.append(
                    f"{item_id}: SKIP entry ZIP SHA-256 mismatch "
                    f"(recorded={recorded_sha or 'missing'}, expected={expected_sha.lower()})."
                )
                continue
            if recorded_def_sha != expected_def_sha:
                problems.append(
                    f"{item_id}: matrix item definition mismatch "
                    f"(recorded={recorded_def_sha or 'missing'}, expected={expected_def_sha})."
                )
                continue
            problems.extend(_check_last_attempt(
                item_id, entry, status="SKIP", expected_sha=expected_sha,
                expected_def_sha=expected_def_sha, expected_unity=expected_unity, expected_test_commit=None,
            ))
            continue
        if status != "PASS":
            problems.append(f"{item_id}: invalid status {status!r}.")
            continue
        recorded_sha = str(entry.get("zipSha256") or "").lower()
        if recorded_sha != expected_sha.lower():
            problems.append(
                f"{item_id}: ZIP SHA-256 mismatch (recorded={recorded_sha or 'missing'}, expected={expected_sha.lower()})."
            )
            continue
        if recorded_def_sha != expected_def_sha:
            problems.append(
                f"{item_id}: matrix item definition mismatch "
                f"(recorded={recorded_def_sha or 'missing'}, expected={expected_def_sha})."
            )
            continue
        if expected_unity is not None and str(entry.get("unityVersion") or "") != expected_unity:
            problems.append(
                f"{item_id}: Unity version mismatch "
                f"(recorded={entry.get('unityVersion') or 'missing'}, expected={expected_unity})."
            )
            continue
        recorded_commit = str(entry.get("testSourceCommit") or "")
        if not recorded_commit:
            problems.append(f"{item_id}: missing testSourceCommit.")
            continue
        if require_clean_test_source and _is_dirty_or_unknown_commit(recorded_commit):
            problems.append(f"{item_id}: testSourceCommit is dirty or unknown ({recorded_commit}).")
            continue
        if expected_test_source_commit is not None and recorded_commit != expected_test_source_commit:
            problems.append(
                f"{item_id}: testSourceCommit mismatch "
                f"(recorded={recorded_commit}, expected={expected_test_source_commit})."
            )
            continue
        problems.extend(_check_last_attempt(
            item_id, entry, status="PASS", expected_sha=expected_sha,
            expected_def_sha=expected_def_sha, expected_unity=expected_unity,
            expected_test_commit=expected_test_source_commit,
        ))
    return problems


def verify_ledger_for_release(
    *,
    ledger_path: pathlib.Path,
    artifact_root: pathlib.Path,
    release_tag: str,
    include_jazzy_wsl2: bool,
    matrix_path: pathlib.Path = DEFAULT_MATRIX_PATH,
    asset_digests_by_name: dict[str, str] | None = None,
    expected_test_source_commit: str | None = None,
    require_clean_test_source: bool = True,
) -> None:
    """Fail-closed release gate checking verification completeness and digest bindings."""
    if not ledger_path.is_file():
        raise RuntimeError(
            f"Verification results file not found: '{ledger_path}'. Run run_release_verification.py first."
        )
    ledger = load_ledger(ledger_path, release_tag=release_tag, matrix_path=matrix_path)
    matrix_items = load_matrix(matrix_path)
    platforms = {"windows_x86_64", "ubuntu_wsl2_x86_64"} if include_jazzy_wsl2 else {"windows_x86_64"}
    expected_digests: dict[str, str] = {}
    for item in matrix_items:
        if item["platform"] not in platforms:
            continue
        rel = str(item["zipRelativePath"]).replace("\\", "/")
        if rel in expected_digests:
            continue
        name = pathlib.PurePosixPath(rel).name
        if asset_digests_by_name is not None and name in asset_digests_by_name:
            expected_digests[rel] = asset_digests_by_name[name]
        else:
            zip_path = artifact_root / pathlib.PurePosixPath(rel)
            if zip_path.is_file():
                expected_digests[rel] = sha256_file(zip_path)
    problems = verify_ledger(
        ledger=ledger,
        matrix_items=matrix_items,
        expected_digests_by_zip=expected_digests,
        release_tag=release_tag,
        platforms=platforms,
        expected_test_source_commit=expected_test_source_commit,
        require_clean_test_source=require_clean_test_source,
    )
    if problems:
        raise RuntimeError(
            f"Release verification gate failed for '{release_tag}':\n"
            + "\n".join(f"  - {problem}" for problem in problems)
        )


def parse_nunit_xml_counts(xml_path: pathlib.Path) -> dict[str, int]:
    """Parse NUnit test-run XML distinguishing passed, failed, skipped, and inconclusive."""
    root = ET.parse(xml_path).getroot()
    counts = {
        "total": int(root.attrib.get("total", "0")),
        "passed": int(root.attrib.get("passed", "0")),
        "failed": int(root.attrib.get("failed", "0")),
        "skipped": int(root.attrib.get("skipped", "0")),
        "inconclusive": int(root.attrib.get("inconclusive", "0")),
    }
    return counts


def parse_nunit_passed_test_names(xml_path: pathlib.Path) -> list[str]:
    """Return leaf names of NUnit test-case elements with result='Passed'."""
    root = ET.parse(xml_path).getroot()
    passed: list[str] = []
    for elem in root.iter("test-case"):
        if elem.attrib.get("result") == "Passed":
            full_name = elem.attrib.get("fullname") or elem.attrib.get("name") or ""
            if full_name:
                passed.append(full_name.rsplit(".", 1)[-1])
    return passed


def parse_vstest_inner_counts(log_text: str) -> dict[str, int] | None:
    """Parse inner NUnit/VSTest counts (English or German locale) including Assume/Inconclusive lines."""
    match = _VSTEST_SUMMARY_EN_RE.search(log_text) or _VSTEST_SUMMARY_DE_RE.search(log_text)
    if not match:
        return None
    failed, passed, skipped, total = (int(match.group(i)) for i in range(1, 5))
    printed_skipped = len(_VSTEST_SKIP_LINE_RE.findall(log_text))
    inconclusive = max(0, printed_skipped - skipped)
    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "inconclusive": inconclusive,
    }
