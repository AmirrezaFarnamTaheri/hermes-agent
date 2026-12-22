"""Approval contexts and consent messages shared by the gate paths."""
from __future__ import annotations

from dataclasses import dataclass

from approval import context as approval_context


@dataclass(frozen=True)
class _Unattended:
    """One non-interactive context and the text every gate uses to explain it."""
    name: str       # "single_query" | "cron" | "unattended"
    cfg_key: str    # approvals.<cfg_key>: approve|deny
    clause: str     # "why nobody can approve" (lower-case sentence fragment)
    scope: str      # "in cron jobs" — completes "To allow ... {scope}"
    trust: str      # execute_code: "approve only if {trust}"
    # A person typed this turn's request and only cannot answer a prompt (-q). Hermes itself started
    # every other context's turn (cron, an unattended platform, a wake), so only those refuse a remote
    # repository write the person never asked for.
    person_asked: bool = False

    def mode(self) -> str:
        # Looked up on the defining module at call time so tests patching the getters keep working.
        return getattr(approval_context, f"_get_{self.name}_approval_mode")()

    def block_message(self, subject: str, *, noun: str, advice: str) -> str:
        return (f"BLOCKED: {subject} but {self.clause}. {advice} To allow {noun} {self.scope}, set "
                f"approvals.{self.cfg_key}: approve in config.yaml.")

    @property
    def exec_tail(self) -> str:
        return (f"{self.clause[0].upper()}{self.clause[1:]}. Use normal tools "
                f"instead, or set approvals.{self.cfg_key}: approve only if {self.trust}.")


_SINGLE_QUERY_CTX = _Unattended(
    "single_query", "single_query_mode",
    "single-query mode (-q) runs without a user present to approve it",
    "in single-query mode", "this single-query run is intentionally trusted", person_asked=True,
)
# A person asked only when no Hermes turn launched the request: a `chat -q` a Kanban wake,
# background process or delegate ran, or a Kanban worker, is that turn's request, not theirs.
_HERMES_LAUNCHED_SINGLE_QUERY_CTX = _Unattended(
    "single_query", "single_query_mode",
    "this single-query run (-q) was started by a Hermes turn, not by a user present to approve it",
    "in single-query mode", "this single-query run is intentionally trusted",
)
_CRON_CTX = _Unattended(
    "cron", "cron_mode", "cron jobs run without a user present to approve it",
    "in cron jobs", "this cron profile is intentionally trusted",
)


@dataclass(frozen=True)
class _GateSpec:
    noun: str                 # "command" | "code" — for the pending STOP text
    transport: bool           # offer the selected plugin transport first
    user_approved: bool       # human approval resets the denial tally
    redact_cli: bool          # CLI prompt + hooks see the redacted copy
    pending_keys: bool        # pending fallback: redacted ``pending_approval`` shape (True)
                              # vs raw ``approval_required`` (False)
    # Message templates. ``{breaker}`` = the denial circuit-breaker addendum,
    # read only where a template shows it (reading it logs when tripped).
    notify_failed: str
    gateway_refused: str      # {reason}{reason_addendum}{timeout_addendum}{breaker}
    transport_denied: str     # {breaker}
    cli_timeout: str          # {breaker}
    cli_denied: str           # {description}{breaker}
    smart_log: str            # {command}{description}{session_key}


_STOP_COMMAND = (
    " The user has NOT consented to this action. Do NOT retry this command, do "
    "NOT rephrase it, and do NOT attempt the same outcome via a different "
    "command. Stop the current workflow and wait for the user to respond before "
    "taking any further destructive or irreversible action."
)
_STOP_ACTION = (
    " The user has NOT consented to this action. Do NOT retry it, do NOT "
    "rephrase it, and do NOT attempt the same outcome via a different path."
)

_COMMAND_GATE = _GateSpec(
    noun="command", transport=True, user_approved=True, redact_cli=False, pending_keys=True,
    notify_failed="BLOCKED: Failed to send approval request to user. Do NOT retry.",
    gateway_refused="BLOCKED: Command {reason}.{reason_addendum}" + _STOP_COMMAND
                    + "{timeout_addendum}{breaker}",
    transport_denied=(
        "BLOCKED: User denied this command through the selected approval "
        "transport. The user has NOT consented to this action. Do NOT retry or "
        "attempt the same outcome through another route.{breaker}"
    ),
    cli_timeout="BLOCKED: Command timed out without user response." + _STOP_COMMAND
                + " Silence is not consent.{breaker}",
    cli_denied="BLOCKED: User denied this command." + _STOP_COMMAND + "{breaker}",
    smart_log="Smart approval: auto-approved '{command}' ({description})",
)
def _code_gate(tool: str) -> _GateSpec:
    """The whole-script gate for a tool that runs model-written Python on this host: execute_code, and
    browser_exec, whose harness exec()s its code here (#157913), each under its own name and approval key."""
    return _GateSpec(
        noun="code", transport=True, user_approved=True, redact_cli=True, pending_keys=True,
        notify_failed=f"BLOCKED: Failed to send {tool} approval request to user. Do NOT retry.",
        gateway_refused=(
            f"BLOCKED: {tool} script {{reason}}.{{reason_addendum}} The user has "
            "NOT consented to running this code. Do NOT retry, do NOT rephrase the "
            "script, and do NOT attempt the same outcome via a different tool.{timeout_addendum}{breaker}"
        ),
        transport_denied=(
            f"BLOCKED: User denied {tool} through the selected approval transport. The user has NOT consented."
        ),
        cli_timeout="BLOCKED: Action timed out without user response." + _STOP_ACTION
                    + " Silence is not consent.{breaker}",
        cli_denied=(
            f"BLOCKED: User denied {tool} script execution (matched "
            "'{description}'). Do NOT retry — the user has explicitly rejected it.{breaker}"
        ),
        smart_log=f"Smart approval: auto-approved {tool} for session {{session_key}}",
    )


_EXECUTE_CODE_GATE = _code_gate("execute_code")
_BROWSER_EXEC_GATE = _code_gate("browser_exec")
# Plugin-escalated tool calls / protected writes: no transport, no breaker,
# no user_approved marker (parity with the historical gate).
_ACTION_GATE = _GateSpec(
    noun="action", transport=False, user_approved=False, redact_cli=False, pending_keys=False,
    notify_failed="BLOCKED: Failed to send approval request to user. Do NOT retry.",
    gateway_refused="BLOCKED: Action {reason}.{reason_addendum}" + _STOP_ACTION
                    + "{timeout_addendum}",
    transport_denied="",
    cli_timeout="BLOCKED: Action timed out without user response." + _STOP_ACTION
                + " Silence is not consent.",
    cli_denied=(
        "BLOCKED: User denied this potentially dangerous action (matched "
        "'{description}'). Do NOT retry — the user has explicitly rejected it."
    ),
    smart_log="",
)
