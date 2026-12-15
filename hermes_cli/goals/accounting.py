"""Measure one run against its own agent, including costs already rolled up by delegation."""
from __future__ import annotations

from contextlib import contextmanager
import math
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent.subagents.results import _parent_finalization_lock
from hermes_constants import hermes_home_key

if TYPE_CHECKING:
    from hermes_cli.goals.manager import GoalState


def _cost(agent: Any) -> float:
    value = getattr(agent, "session_estimated_cost_usd", 0.0)
    detached = getattr(agent, "_detached_goal_cost", 0.0)
    return ((value if type(value) in (float, int) else 0.0)
            - (detached if type(detached) in (float, int) else 0.0))


@dataclass(frozen=True)
class GoalUsage:
    agent: Any
    initial_cost: float
    initial_failure: Any

    @classmethod
    def capture(cls, agent: Any) -> GoalUsage:
        return cls(agent, _cost(agent), getattr(agent, "_last_delegation_failure", None))

    def delta(self, agent: Any) -> dict[str, Any]:
        if agent is not self.agent:
            return {}
        failure = getattr(agent, "_last_delegation_failure", None)
        signature = failure[1] if isinstance(failure, tuple) and failure is not self.initial_failure else None
        return {"turn_cost_usd": max(0.0, _cost(agent) - self.initial_cost), "failure_signature": signature}


def record_turn_outcome(state: GoalState, *, cost_usd: float = 0.0, failure_signature: str | None = None) -> None:
    """Update accumulated turn cost and consecutive identical-failure tallies."""
    if isinstance(cost_usd, (int, float)) and not isinstance(cost_usd, bool) and math.isfinite(cost_usd) and cost_usd > 0.0:
        state.spent_cost_usd = round(state.spent_cost_usd + float(cost_usd), 8)
    sig = (failure_signature or "").strip()
    if not sig:
        state.repeated_failure_count = 0
        state.last_failure_fingerprint = None
    elif sig == state.last_failure_fingerprint:
        state.repeated_failure_count += 1
    else:
        state.last_failure_fingerprint = sig
        state.repeated_failure_count = 1


def autonomous_budget_exceeded(state: GoalState, *, now: float | None = None) -> str | None:
    """Return an escalation reason when any configured cost, wall-clock, or repeat-failure budget is spent."""
    if state.max_cost_usd is not None and state.max_cost_usd > 0.0 and state.spent_cost_usd >= state.max_cost_usd:
        return f"cost budget reached (${state.spent_cost_usd:.4f} >= ${state.max_cost_usd:.4f})"
    if state.max_elapsed_seconds is not None and state.max_elapsed_seconds > 0 and state.created_at > 0.0:
        cur = time.time() if now is None else float(now)
        if cur - state.created_at >= state.max_elapsed_seconds:
            return f"elapsed budget reached ({int(cur - state.created_at)}s >= {state.max_elapsed_seconds}s)"
    if (
        state.max_repeated_failures is not None
        and state.max_repeated_failures > 0
        and state.repeated_failure_count >= state.max_repeated_failures
    ):
        return f"repeated failure limit reached ({state.repeated_failure_count}x on {state.last_failure_fingerprint})"
    return None

def budget_summary(state: GoalState) -> str:
    fields = []
    if state.max_cost_usd:
        fields.append(f"${state.spent_cost_usd:g}/${state.max_cost_usd:g} estimated")
    if state.max_elapsed_seconds:
        fields.append(f"{state.max_elapsed_seconds}s elapsed limit")
    if state.max_repeated_failures:
        fields.append(f"{state.repeated_failure_count}/{state.max_repeated_failures} repeated failures")
    return ", " + ", ".join(fields) if fields else ""


def parse_limits(arg: str) -> tuple[str, dict]:
    """Parse only the leading options, so objective text stays literal."""
    limits = {}
    options = {"--max-cost": ("max_cost_usd", float), "--max-seconds": ("max_elapsed_seconds", int),
               "--max-failures": ("max_repeated_failures", int)}
    while arg.startswith("--max-"):
        parts = arg.split(None, 2)
        if len(parts) != 3 or parts[0] not in options:
            raise ValueError("Expected /goal [--max-cost USD] [--max-seconds N] [--max-failures N] <objective>")
        field, convert = options[parts[0]]
        value = convert(parts[1])
        if field in limits or value <= 0 or (convert is float and not math.isfinite(value)):
            raise ValueError(f"{parts[0]} requires a single positive finite value")
        limits[field] = value
        arg = parts[2]
    return arg, limits


@dataclass
class TurnMeter:
    session_id: str
    started: float
    home: str
    closed: bool = False

    def late_charge(self, cost: float, failure: str | None) -> bool:
        """A detached worker keeps the original turn identity after the parent returns."""
        if not self.closed:
            return False
        if hermes_home_key() == self.home:
            _settle(self, cost, failure, None)
        return True


@contextmanager
def meter_turn(agent: Any, session_id: str | None, *, manager=None):
    """Serialize the turn boundary with child rollup so every delta is charged once."""
    if not session_id or not hasattr(agent, "__dict__"):
        yield
        return
    meter = TurnMeter(session_id, time.time(), hermes_home_key())
    lock = _parent_finalization_lock(agent)
    with lock:
        usage = GoalUsage.capture(agent)
        agent._goal_turn_meter = meter
    try:
        yield
    finally:
        with lock:
            meter.closed = True
            if getattr(agent, "_goal_turn_meter", None) is meter:
                del agent._goal_turn_meter
            delta = usage.delta(agent)
            _settle(meter, delta["turn_cost_usd"], delta["failure_signature"], manager)


def _settle(meter: TurnMeter, cost: float, failure: str | None, manager) -> None:
    from hermes_cli.goals.manager import GoalManager  # health: allow PLC0415 -- manager owns persistence and imports accounting

    if isinstance(manager, GoalManager) and manager.session_id == meter.session_id:
        mgr = manager
        mgr.refresh()
    else:
        mgr = GoalManager(meter.session_id)
    state = mgr.state
    if state is None or not mgr.has_goal() or state.created_at > meter.started:
        return
    with mgr.unless_replaced():
        state.record_turn_outcome(cost_usd=cost, failure_signature=failure)
        reason = state.autonomous_budget_exceeded()
        if reason and mgr.judges_after_turn():
            mgr.pause(reason=reason)
        else:
            mgr._save()
