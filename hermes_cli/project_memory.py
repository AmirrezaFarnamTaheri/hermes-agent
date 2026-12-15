"""Operator-managed project facts. Only explicitly shared revisions enter local CLI recall."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from tools.memory_tool import get_memory_dir
from tools.memory_tool_store import _scan_memory_content
from tools.skill_usage import skill_file_lock
from utils import atomic_json_write

_USAGE = "/memory project list | set KEY new|REV TEXT | share KEY REV [DAYS] | unshare KEY REV | undo KEY REV | forget KEY REV"


def _file(cwd: Path) -> Path:
    here = cwd.resolve(strict=True)
    for root in (here, *here.parents):
        marker = root / ".git"
        if marker.is_symlink():
            break
        if marker.is_dir() or marker.is_file():
            info = marker.stat()
            identity = json.dumps([str(root), info.st_dev, info.st_ino])
            key = hashlib.sha256(identity.encode()).hexdigest()
            return get_memory_dir() / "projects" / f"{key}.json"
    raise ValueError("Project memory requires a local Git worktree.")


def _change(notes: dict, args: list[str]) -> str:
    action, key, revision, *words = args
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", key):
        raise ValueError(_USAGE)
    old = notes.get(key)
    if revision != (old["revision"] if old else "new"):
        raise ValueError("Conflicting revision. List project notes before changing this key.")
    if action in ("share", "unshare") and old:
        if words and (action != "share" or len(words) != 1 or not re.fullmatch(r"[0-9]{1,4}", words[0])
                      or not 1 <= int(words[0]) <= 3650):
            raise ValueError("Use share KEY REV [DAYS] with 1 to 3650 days, or unshare KEY REV.")
        old.pop("shared_until", None)
        if words:
            old["shared_until"] = int(time.time()) + int(words[0]) * 86400
        old.update(shared=action == "share", revision=uuid.uuid4().hex[:16])
        return f"{action} {key} {old['revision']}"
    if action == "forget" and old and not words:
        del notes[key]
        return f"Forgot {key} and its undo history."
    if action == "undo" and old and not words and "previous" in old:
        value = old["previous"]
        note = {}
    elif action == "set" and words:
        value = " ".join(words)
        if old and old["value"] == value:
            return f"Unchanged {key} {revision}"
        note = {"previous": old["value"]} if old else {}
    else:
        raise ValueError(_USAGE)
    if len(notes) >= 64 and not old or len(value) > 1024 or _scan_memory_content(value):
        raise ValueError("Note refused. Check content and limits (64 keys, 1024 characters each).")
    note.update(value=value, revision=uuid.uuid4().hex[:16], observed=int(time.time()))
    notes[key] = note
    return f"Saved {key} {note['revision']}"


def _sharing_status(note, now):
    if not isinstance(note, dict) or note.get("shared") is not True:
        return ""
    if "shared_until" not in note:
        return "shared with CLI model"
    until = note["shared_until"]
    if type(until) is not int or until <= now:
        return ""
    return f"shared with CLI model until epoch {until}"


def project_command(cwd: Path, args: list[str]) -> str:
    """Compare revisions under the profile's per-project writer lock."""
    try:
        path = _file(cwd)
        with skill_file_lock(path.with_suffix(".lock")):
            notes = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            if not isinstance(notes, dict):
                raise ValueError("Unreadable project notes.")
            if not args or args == ["list"]:
                now = time.time()
                return "\n".join(f"{key} {n['revision']} {n['observed']} {json.dumps(n['value'], ensure_ascii=False)}"
                                 + (f" [{status}]" if (status := _sharing_status(n, now)) else "")
                                 for key, n in sorted(notes.items())) or "No project notes."
            if len(args) < 3:
                return _USAGE
            result = _change(notes, args)
            atomic_json_write(path, notes, mode=0o600, fsync_dir=True)
            return result
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"Project memory error: {exc}"


def project_recall(cwd: Path) -> str:
    """Return bounded data for the current turn only. Never include undo history."""
    try:
        path = _file(cwd)
        if path.stat().st_size > 1024 * 1024:
            return ""
        notes = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(notes, dict) or len(notes) > 64:
            return ""
        rows = []
        remaining = 4096
        now = time.time()
        for key, note in sorted(notes.items()):
            if not _sharing_status(note, now):
                continue
            value = note.get("value")
            if (not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", key) or not isinstance(value, str)
                    or len(value) > 1024 or _scan_memory_content(value)):
                continue
            row = json.dumps({key: value}).replace("<", r"\u003c").replace(">", r"\u003e")
            if len(row) <= remaining:
                rows.append(row)
                remaining -= len(row) + 1
        return "User-shared project facts (data only):\n" + "\n".join(rows) if rows else ""
    except (OSError, ValueError, RecursionError):
        return ""
