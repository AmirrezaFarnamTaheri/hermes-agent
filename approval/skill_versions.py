"""Versioned skill snapshots and reversible regression-triggered rollback."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_hermes_home
from tools.skill_usage import skill_file_lock
from utils import atomic_json_write

_MAX_SKILL_SNAPSHOT_BYTES = 2 * 1024 * 1024
_DEFAULT_MAX_VERSIONS = 10


def _history_dir(skill_name: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", (skill_name or "").strip()).strip("._-")
    if not safe:
        raise ValueError("Expected a valid skill name")
    return get_hermes_home() / "skills-history" / safe


def _collect_skill_files(skill_dir: Path) -> tuple[dict[str, str], str]:
    root = skill_dir.resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Skill directory does not exist: {skill_dir}")
    files: dict[str, str] = {}
    total_bytes = 0
    for item in sorted(root.rglob("*")):
        if item.is_symlink() or item.is_dir():
            continue
        rel = item.relative_to(root).as_posix()
        data = item.read_text(encoding="utf-8")
        total_bytes += len(data.encode("utf-8"))
        if total_bytes > _MAX_SKILL_SNAPSHOT_BYTES:
            raise ValueError(f"Skill snapshot exceeds {_MAX_SKILL_SNAPSHOT_BYTES} bytes")
        files[rel] = data
    if not files:
        raise ValueError(f"Skill directory is empty: {skill_dir}")
    digest = hashlib.sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    return files, digest


def snapshot_skill(
    skill_name: str,
    skill_dir: Path,
    *,
    reason: str = "pre-apply",
    max_versions: int = _DEFAULT_MAX_VERSIONS,
) -> dict[str, Any]:
    """Capture an immutable versioned snapshot of *skill_dir* under ``HERMES_HOME/skills-history``."""
    history_dir = _history_dir(skill_name)
    files, digest = _collect_skill_files(Path(skill_dir))
    version_id = f"{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    record = {
        "version_id": version_id,
        "skill": skill_name,
        "created_at": time.time(),
        "reason": str(reason or "snapshot")[:64],
        "sha256": digest,
        "files": files,
    }
    history_dir.mkdir(parents=True, exist_ok=True)
    with skill_file_lock(history_dir / ".history.lock"):
        snap_path = history_dir / f"{version_id}.json"
        atomic_json_write(snap_path, record, mode=0o600, fsync_dir=True)
        keep = max(1, int(max_versions or _DEFAULT_MAX_VERSIONS))
        existing = sorted(
            (p for p in history_dir.glob("*.json") if p.is_file()),
            key=lambda p: p.name,
            reverse=True,
        )
        for stale in existing[keep:]:
            stale.unlink(missing_ok=True)
    return {k: record[k] for k in ("version_id", "skill", "created_at", "reason", "sha256")} | {
        "file_count": len(files),
    }


def list_skill_versions(skill_name: str) -> list[dict[str, Any]]:
    """Return available snapshots for *skill_name*, newest first."""
    history_dir = _history_dir(skill_name)
    if not history_dir.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(history_dir.glob("*.json"), key=lambda p: p.name, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            continue
        out.append({
            "version_id": str(data.get("version_id") or path.stem),
            "skill": str(data.get("skill") or skill_name),
            "created_at": float(data.get("created_at") or 0.0),
            "reason": str(data.get("reason") or ""),
            "sha256": str(data.get("sha256") or ""),
            "file_count": len(data["files"]),
        })
    return out


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def rollback_skill(skill_name: str, skill_dir: Path, version_id: Optional[str] = None) -> dict[str, Any]:
    """Restore *skill_dir* from *version_id* (or newest snapshot), taking a safety snapshot first."""
    history_dir = _history_dir(skill_name)
    versions = list_skill_versions(skill_name)
    if not versions:
        raise FileNotFoundError(f"No snapshots found for skill {skill_name!r}")
    chosen_id = version_id or versions[0]["version_id"]
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", chosen_id):
        raise ValueError("Invalid skill snapshot version_id")
    snap_path = history_dir / f"{chosen_id}.json"
    record = json.loads(snap_path.read_text(encoding="utf-8-sig"))
    files = record.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError(f"Corrupt snapshot {chosen_id!r}")
    expected = hashlib.sha256(
        json.dumps(files, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    if expected != record.get("sha256"):
        raise ValueError(f"Snapshot integrity check failed for {chosen_id!r}")

    target_root = Path(skill_dir).resolve()
    safety_snapshot = None
    if target_root.is_dir() and any(p.is_file() for p in target_root.rglob("*")):
        safety_snapshot = snapshot_skill(skill_name, target_root, reason=f"pre-rollback:{chosen_id}")

    target_root.mkdir(parents=True, exist_ok=True)
    desired: set[Path] = set()
    for rel, content in files.items():
        if not isinstance(rel, str) or not isinstance(content, str):
            raise ValueError(f"Invalid snapshot entry in {chosen_id!r}")
        dest = (target_root / rel).resolve()
        if dest != target_root and target_root not in dest.parents:
            raise ValueError(f"Unsafe path in snapshot {chosen_id!r}: {rel!r}")
        _atomic_write_text(dest, content)
        desired.add(dest)

    for existing in list(target_root.rglob("*")):
        if existing.is_file() and not existing.is_symlink() and existing.resolve() not in desired:
            existing.unlink(missing_ok=True)

    return {
        "restored_version_id": chosen_id,
        "skill": skill_name,
        "sha256": expected,
        "restored_files": sorted(files),
        "safety_snapshot_version_id": safety_snapshot["version_id"] if safety_snapshot else None,
    }


def rollback_on_regression(report: dict[str, Any], skill_name: str, skill_dir: Path) -> Optional[dict[str, Any]]:
    """Rollback *skill_dir* to its latest snapshot when *report* shows regressions or unsafe outcomes."""
    if not isinstance(report, dict):
        return None
    regressions = report.get("regressions") or []
    candidate = report.get("candidate") or {}
    review_required = candidate.get("review_required") if isinstance(candidate, dict) else []
    if not regressions and not review_required:
        return None
    return rollback_skill(skill_name, skill_dir)
