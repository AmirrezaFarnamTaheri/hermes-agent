"""Shared persistent approval-mode command logic.

Approval mode is profile-scoped configuration, not conversation state. Changing it affects
subsequent terminal guard checks immediately because approval.py loads config on each check; it must
not rebuild a live agent or mutate its system prompt/tool schema, preserving the prompt-cache
prefix.
"""

from __future__ import annotations

import json
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from io import StringIO
from typing import Optional

VALID_APPROVAL_MODES = ("manual", "smart", "off")


@dataclass(frozen=True)
class ApprovalModeResult:
    ok: bool
    mode: str
    changed: bool
    message: str


def _effective_mode() -> str:
    """Return the exact mode enforced by the terminal approval guard."""
    from approval.context import _get_approval_mode
    return _get_approval_mode()


def run_approval_mode_command(requested_mode: Optional[str]) -> ApprovalModeResult:
    """Inspect or persist ``approvals.mode`` through canonical config APIs."""
    current = _effective_mode()
    requested = (requested_mode or "").strip().lower()

    if not requested:
        return ApprovalModeResult(True, current, False, f"Approval mode: {current} (persistent profile setting).")
    if requested not in VALID_APPROVAL_MODES:
        return ApprovalModeResult(False, current, False, "Usage: /approvals [manual|smart|off]")

    # set_config_value is the canonical managed-scope/write-safety chokepoint. It reports managed
    # policy through stderr + SystemExit, and the fail-closed write guard raises RuntimeError on an
    # unparseable config.yaml; capture both for slash-command output instead of terminating the
    # interactive worker.
    from hermes_cli.config import set_config_value
    output = StringIO()
    try:
        with redirect_stdout(output), redirect_stderr(output):
            set_config_value("approvals.mode", requested)
    except SystemExit:
        detail = output.getvalue().strip() or "Approval mode is managed and cannot be changed."
        return ApprovalModeResult(False, current, False, detail)
    except Exception as exc:
        return ApprovalModeResult(False, current, False, f"Failed to save approval mode: {exc}")

    effective = _effective_mode()
    if effective != requested:
        return ApprovalModeResult(
            False, effective, False,
            f"Approval mode remains {effective}; the requested value did not become effective.",
        )
    return ApprovalModeResult(
        True, effective, effective != current, f"Approval mode: {effective} (persistent profile setting).",
    )


def session_approval_command(session_id: str, args: str) -> str:
    """The controlling local CLI can inspect or reduce its own temporary permissions."""
    from approval.gate import restrict_session_grant, session_grants

    words = args.split(None, 2)
    if words == ["grants"]:
        return json.dumps(session_grants(session_id), ensure_ascii=True, sort_keys=True)
    if words and words[0] == "revoke" and len(words) >= 2:
        changed = restrict_session_grant(session_id, args.split(None, 1)[1])
    elif len(words) == 3 and words[0] == "expire" and words[1].isascii() and words[1].isdigit():
        try:
            changed = restrict_session_grant(session_id, words[2], int(words[1]))
        except ValueError:
            return "Use a lifetime between 1 and 86400 seconds."
    else:
        return "Use /approvals grants, /approvals revoke PATTERN or /approvals expire SECONDS PATTERN."
    return ("Session grant updated. Persistent approvals are unchanged." if changed
            else "No matching temporary grant for this session.")
