"""Operator-managed project facts. Only explicitly shared revisions enter local CLI recall."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Optional

from hermes_cli._subprocess_compat import harden_git_argv, workspace_git
from utils.git import run_git
from tools.memory_tool import get_memory_dir
from tools.memory_tool_store import _scan_memory_content
from tools.skill_usage import skill_file_lock
from utils import atomic_json_write

_USAGE = (
    "/memory project list | why KEY | prune | set KEY new|REV [--source=LABEL] [--confidence=high|medium|low] TEXT "
    "| share KEY REV [DAYS] [--at-head] | unshare KEY REV | undo KEY REV | forget KEY REV"
)
_HISTORY_LIMIT = 5
_MAX_PROJECT_BYTES = 1024 * 1024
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


def _history_entry(note: dict) -> dict:
    # Never carry a sharing grant across revisions, including an undo.
    return {key: note[key] for key in ("value", "observed", "source", "confidence") if key in note}


def _history(note: dict) -> list[dict]:
    prior = note.get("history")
    if isinstance(prior, list):
        return [
            _history_entry(entry) for entry in prior[-_HISTORY_LIMIT:]
            if isinstance(entry, dict) and isinstance(entry.get("value"), str)
        ]
    if isinstance(note.get("previous"), str):
        return [{"value": note["previous"]}]
    return []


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


def _normalized(key: str) -> str:
    return re.sub(r"[._-]+", ".", key.lower())


def _existing_key(notes: dict, key: str) -> str:
    """Keep spelling stable and let operators address pre-existing collisions exactly."""
    if key in notes:
        return key
    normalized = _normalized(key)
    matches = [k for k in notes if _normalized(k) == normalized]
    if len(matches) > 1:
        raise ValueError("Conflicting spellings. Use an exact key from the project list.")
    return matches[0] if matches else key


def _current_commit(cwd: Path) -> str | None:
    try:
        guarded = workspace_git(cwd)
        if guarded is None:
            return None
        result = run_git(harden_git_argv(["rev-parse", "--verify", "HEAD^{commit}"]),
                         cwd=cwd, env=guarded.env, timeout=2, git=guarded.git)
    except (OSError, subprocess.TimeoutExpired):
        return None
    oid = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", oid):
        return None
    return oid


def _shared_head(cwd: Path, notes: dict) -> str | None:
    if any(isinstance(n, dict) and n.get("shared") is True and "shared_head" in n for n in notes.values()):
        return _current_commit(cwd)
    return None


def _explain(notes: dict, key: str, head: str | None) -> str:
    key = _existing_key(notes, key)
    note = notes.get(key)
    if not note:
        return "No matching project note."
    status = _share_states(notes, head)[0][key] or "private"
    previous = f", supersedes {note['supersedes']}" if note.get("supersedes") else ""
    return (f"{key} revision {note['revision']}{previous}, observed {note['observed']}"
            f"{_provenance_badge(note)}, {status}, {len(_history(note))} undo steps available.")


def _set_share(old: dict, action: str, key: str, words: list[str], cwd: Path) -> str:
    at_head = action == "share" and words[-1:] == ["--at-head"]
    if at_head:
        words.pop()
    if words and (action != "share" or len(words) != 1 or not re.fullmatch(r"[0-9]{1,4}", words[0])
                  or not 1 <= int(words[0]) <= 3650):
        raise ValueError("Use share KEY REV [DAYS] [--at-head] with 1 to 3650 days, or unshare KEY REV.")
    old.pop("shared_head", None)
    if at_head:
        commit = _current_commit(cwd)
        if not commit:
            raise ValueError("Cannot verify the current Git commit. Note sharing is unchanged.")
        old["shared_head"] = commit
    old.pop("shared_until", None)
    if words:
        old["shared_until"] = int(time.time()) + int(words[0]) * 86400
    old.update(shared=action == "share", revision=uuid.uuid4().hex[:16])
    return f"{action} {key} {old['revision']}"


def _change(notes: dict, args: list[str], cwd: Path) -> str:
    action, key, revision, *words = args
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,64}", key):
        raise ValueError(_USAGE)
    key = _existing_key(notes, key)
    old = notes.get(key)
    if revision != (old["revision"] if old else "new"):
        raise ValueError("Conflicting revision. List project notes before changing this key.")
    if action in ("share", "unshare") and old:
        return _set_share(old, action, key, words, cwd)
    if action == "forget" and old and not words:
        del notes[key]
        return f"Forgot {key} and its undo history."
    hints: list[str] = []
    if action == "undo" and old and not words and ("previous" in old or old.get("history")):
        history = _history(old)
        if not history:
            raise ValueError(_USAGE)
        note = history.pop()
        value = note["value"]
        if history:
            note["history"] = history
            note["previous"] = history[-1]["value"]
    elif action == "set" and words:
        value, source, confidence = _parse_set_words(words)
        if not value:
            raise ValueError(_USAGE)
        if old and old["value"] == value and source == old.get("source") and confidence == old.get("confidence"):
            return f"Unchanged {key} {revision}"
        history = (_history(old) + [_history_entry(old)])[-_HISTORY_LIMIT:] if old else []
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
    if old:
        note["supersedes"] = old["revision"]
    note.setdefault("observed", int(time.time()))
    note.update(value=value, revision=uuid.uuid4().hex[:16])
    notes[key] = note
    prefix = f"[{'; '.join(hints)}] " if hints else ""
    return f"{prefix}Saved {key} {note['revision']}"


def _sharing_status(note, now, head):
    if not isinstance(note, dict) or note.get("shared") is not True:
        return ""
    if "shared_head" in note and (head is None or note["shared_head"] != head):
        return "stale"
    label = "shared with CLI model"
    if "shared_head" in note:
        label += f" at {head[:12]}"
    if "shared_until" not in note:
        return label
    until = note["shared_until"]
    if type(until) is not int or until <= now:
        return ""
    return f"{label} until epoch {until}"


def _share_states(notes: dict, head: str | None) -> tuple[dict[str, str], set[str]]:
    """Withhold contradictory legacy aliases until the operator chooses one."""
    now = time.time()
    statuses = {k: _sharing_status(n, now, head) for k, n in notes.items()}
    active: dict[str, list[str]] = {}
    for key, status in statuses.items():
        if status and status != "stale":
            active.setdefault(_normalized(key), []).append(key)
    eligible = set()
    for aliases in active.values():
        if len(aliases) > 1 and any(notes[key].get("value") != notes[aliases[0]].get("value") for key in aliases):
            for key in aliases:
                statuses[key] = "conflict: unshare or edit competing spellings"
        else:
            eligible.add(aliases[0])
    return statuses, eligible


def _provenance_badge(note: dict) -> str:
    parts = []
    if isinstance(src := note.get("source"), str) and src:
        parts.append(f"source={src}")
    if isinstance(conf := note.get("confidence"), str) and conf:
        parts.append(f"confidence={conf}")
    return f" [{', '.join(parts)}]" if parts else ""


def _fit_history(notes: dict) -> None:
    """Trim oldest undo steps first without discarding current values or shares."""
    def size():
        return len(json.dumps(notes, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    if size() <= _MAX_PROJECT_BYTES:
        return
    for note in notes.values():
        if note.get("history"):
            note.pop("previous", None)
    while size() > _MAX_PROJECT_BYTES:
        candidates = [note for note in notes.values() if note.get("history")]
        if not candidates:
            raise ValueError("Project notes exceed the recall size limit.")
        oldest = min(candidates, key=lambda note: note["history"][0].get("observed", 0))
        oldest["history"].pop(0)


def project_command(cwd: Path, args: list[str]) -> str:
    """Compare revisions under the profile's per-project writer lock."""
    try:
        path = _file(cwd)
        with skill_file_lock(path.with_suffix(".lock")):
            notes = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            if not isinstance(notes, dict):
                raise ValueError("Unreadable project notes.")
            if not args or args == ["list"]:
                statuses, _ = _share_states(notes, _shared_head(cwd, notes))
                return "\n".join(
                    f"{key} {n['revision']} {n['observed']} {json.dumps(n['value'], ensure_ascii=False)}"
                    + _provenance_badge(n)
                    + (f" [{status}]" if (status := statuses[key]) else "")
                    for key, n in sorted(notes.items())
                ) or "No project notes."
            if len(args) == 2 and args[0] == "why":
                return _explain(notes, args[1], _shared_head(cwd, notes))
            if args == ["prune"]:
                pruned = _prune_expired(notes, time.time())
                if pruned:
                    atomic_json_write(path, notes, mode=0o600, fsync_dir=True, indent=None, separators=(",", ":"))
                return f"Pruned {pruned} expired project note share(s)."
            if len(args) < 3:
                return _USAGE
            result = _change(notes, args, cwd)
            _fit_history(notes)
            atomic_json_write(path, notes, mode=0o600, fsync_dir=True, indent=None, separators=(",", ":"))
            return result
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"Project memory error: {exc}"


def project_recall(cwd: Path) -> str:
    """Return bounded data for the current turn only. Never include undo history."""
    try:
        path = _file(cwd)
        if path.stat().st_size > _MAX_PROJECT_BYTES:
            return ""
        notes = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(notes, dict) or len(notes) > 64:
            return ""
        rows = []
        remaining = 4096
        _, eligible = _share_states(notes, _shared_head(cwd, notes))
        for key, note in sorted(notes.items()):
            if key not in eligible:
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
