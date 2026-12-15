"""Operator-managed project facts. Only explicitly shared revisions enter local CLI recall."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Optional

from tools.memory_tool import get_memory_dir
from tools.memory_tool_store import _scan_memory_content
from tools.skill_usage import skill_file_lock
from utils import atomic_json_write

_USAGE = (
    "/memory project list | prune | set KEY new|REV [--source=LABEL] [--confidence=high|medium|low] TEXT "
    "| share KEY REV [DAYS] | unshare KEY REV | undo KEY REV | forget KEY REV"
)
_HISTORY_LIMIT = 5
_CONFIDENCE_LEVELS = frozenset({"high", "medium", "low"})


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


def _parse_set_words(words: list[str]) -> tuple[str, Optional[str], Optional[str]]:
    source: Optional[str] = None
    confidence: Optional[str] = None
    text_words: list[str] = []
    for token in words:
        if not text_words and token.startswith("--source="):
            candidate = token[len("--source="):].strip()
            if not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,64}", candidate):
                raise ValueError("Invalid --source label (use 1-64 safe characters).")
            source = candidate
        elif not text_words and token.startswith("--confidence="):
            candidate = token[len("--confidence="):].strip().lower()
            if candidate not in _CONFIDENCE_LEVELS:
                raise ValueError("Invalid --confidence level (use high, medium, or low).")
            confidence = candidate
        else:
            text_words.append(token)
    return " ".join(text_words), source, confidence


def _related_key_hints(notes: dict, key: str, old: Optional[dict]) -> list[str]:
    hints: list[str] = []
    if old is not None:
        hints.append(f"supersedes {old['revision']}")
    stem = re.split(r"[._-]+", key.lower(), maxsplit=1)[0]
    if stem:
        siblings = [
            other for other in sorted(notes)
            if other != key and re.split(r"[._-]+", other.lower(), maxsplit=1)[0] == stem
        ]
        if siblings:
            hints.append(f"related keys: {', '.join(siblings[:3])}")
    return hints


def _push_history(old: Optional[dict]) -> list[dict]:
    if not old:
        return []
    prior = old.get("history")
    history = [
        {"value": entry["value"], "observed": int(entry.get("observed") or 0)}
        for entry in prior
        if isinstance(entry, dict) and isinstance(entry.get("value"), str)
    ] if isinstance(prior, list) else []
    history.append({"value": old["value"], "observed": int(old.get("observed") or 0)})
    return history[-_HISTORY_LIMIT:]


def _pop_undo(old: dict) -> tuple[str, list[dict]]:
    prior = old.get("history")
    if isinstance(prior, list):
        valid = [
            {"value": entry["value"], "observed": int(entry.get("observed") or 0)}
            for entry in prior
            if isinstance(entry, dict) and isinstance(entry.get("value"), str)
        ]
        if valid:
            target = valid.pop()
            return target["value"], valid
    if "previous" in old:
        return old["previous"], []
    raise ValueError(_USAGE)


def _prune_expired(notes: dict, now: float) -> int:
    pruned = 0
    for note in notes.values():
        if isinstance(note, dict) and note.get("shared") is True and "shared_until" in note:
            until = note.get("shared_until")
            if type(until) is not int or until <= now:
                note["shared"] = False
                note.pop("shared_until", None)
                pruned += 1
    return pruned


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
    hints: list[str] = []
    if action == "undo" and old and not words and ("previous" in old or old.get("history")):
        value, history = _pop_undo(old)
        note: dict = {"history": history} if history else {}
        if history:
            note["previous"] = history[-1]["value"]
    elif action == "set" and words:
        value, source, confidence = _parse_set_words(words)
        if not value:
            raise ValueError(_USAGE)
        if old and old["value"] == value and source == old.get("source") and confidence == old.get("confidence"):
            return f"Unchanged {key} {revision}"
        history = _push_history(old)
        note = {"previous": old["value"], "history": history} if old else {}
        if source is not None:
            note["source"] = source
        if confidence is not None:
            note["confidence"] = confidence
        hints = _related_key_hints(notes, key, old)
    else:
        raise ValueError(_USAGE)
    if len(notes) >= 64 and not old or len(value) > 1024 or _scan_memory_content(value):
        raise ValueError("Note refused. Check content and limits (64 keys, 1024 characters each).")
    note.update(value=value, revision=uuid.uuid4().hex[:16], observed=int(time.time()))
    notes[key] = note
    prefix = f"[{'; '.join(hints)}] " if hints else ""
    return f"{prefix}Saved {key} {note['revision']}"


def _sharing_status(note, now):
    if not isinstance(note, dict) or note.get("shared") is not True:
        return ""
    if "shared_until" not in note:
        return "shared with CLI model"
    until = note["shared_until"]
    if type(until) is not int or until <= now:
        return ""
    return f"shared with CLI model until epoch {until}"


def _provenance_badge(note: dict) -> str:
    parts = []
    if isinstance(src := note.get("source"), str) and src:
        parts.append(f"source={src}")
    if isinstance(conf := note.get("confidence"), str) and conf:
        parts.append(f"confidence={conf}")
    return f" [{', '.join(parts)}]" if parts else ""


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
                return "\n".join(
                    f"{key} {n['revision']} {n['observed']} {json.dumps(n['value'], ensure_ascii=False)}"
                    + _provenance_badge(n)
                    + (f" [{status}]" if (status := _sharing_status(n, now)) else "")
                    for key, n in sorted(notes.items())
                ) or "No project notes."
            if args == ["prune"]:
                pruned = _prune_expired(notes, time.time())
                if pruned:
                    atomic_json_write(path, notes, mode=0o600, fsync_dir=True)
                return f"Pruned {pruned} expired project note share(s)."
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
