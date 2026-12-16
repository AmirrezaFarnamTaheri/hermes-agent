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


def restore_limits(data: dict[str, Any]) -> dict[str, Any]:
    """Read old goals without enabling any new budget constraints."""
    return dict(
        max_delegate_cost_usd=float(data.get("max_delegate_cost_usd") or 0.0),
        delegate_cost_usd=float(data.get("delegate_cost_usd") or 0.0),
        reserve_cost_usd=float(data.get("reserve_cost_usd") or 0.0),
        forecast_cost_usd=float(data.get("forecast_cost_usd") or 0.0),
        max_cost_usd=(float(data["max_cost_usd"]) if data.get("max_cost_usd") is not None else None),
        max_elapsed_seconds=(int(data["max_elapsed_seconds"]) if data.get("max_elapsed_seconds") is not None else None),
        max_repeated_failures=(int(data["max_repeated_failures"]) if data.get("max_repeated_failures") is not None else None),
        last_failure_fingerprint=(str(data["last_failure_fingerprint"]) if data.get("last_failure_fingerprint") else None),
    )


def validate_limits(max_cost_usd: float | None, max_delegate_cost_usd: float, reserve_cost_usd: float,
                    max_elapsed_seconds: int | None, max_repeated_failures: int | None) -> None:
    if max_cost_usd is not None and (
        type(max_cost_usd) not in (int, float) or not math.isfinite(max_cost_usd) or max_cost_usd < 0
    ):
        raise ValueError("Expected a finite nonnegative cost limit")
    validate_allocation(max_cost_usd, max_delegate_cost_usd, reserve_cost_usd)
    for limit in (max_elapsed_seconds, max_repeated_failures):
        if limit is not None and (type(limit) is not int or limit < 0):
            raise ValueError("Expected a nonnegative integer for elapsed seconds and repeated failures")


def validate_allocation(total: float | None, delegated: float, reserve: float) -> None:
    for value in (delegated, reserve):
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError("Expected finite nonnegative delegation and reserve amounts")
    if reserve and reserve >= (total or 0):
        raise ValueError("--reserve-cost requires a larger --max-cost")
    if total and delegated > total - reserve + 1e-12:
        raise ValueError("--max-delegate-cost exceeds the available work budget")


def planning_hint(state: GoalState) -> str:
    """Adapt only the next continuation, leaving the cached conversation prefix intact."""
    if not state.reserve_cost_usd and not state.max_delegate_cost_usd:
        return ""
    advice = "Check independent evidence before declaring completion."
    if "timeout" in (state.last_failure_fingerprint or ""):
        advice = "After a timeout, reconcile any side effects before retrying. Narrow the next check."
    elif state.repeated_failure_count:
        advice = "Change strategy instead of repeating the failed operation. Check prerequisites first."
    elif state.reserve_cost_usd and state.max_cost_usd and (
        state.spent_cost_usd + 2 * state.forecast_cost_usd + state.reserve_cost_usd >= state.max_cost_usd
    ):
        advice = "Prioritize verification and checkpoint unfinished work. Avoid further fan-out."
    return f"\n\nResource plan{budget_summary(state)}. {advice}"


def record_turn_outcome(state: GoalState, *, cost_usd: float = 0.0, failure_signature: str | None = None) -> None:
    """Update accumulated turn cost and consecutive identical-failure tallies."""
    if isinstance(cost_usd, (int, float)) and not isinstance(cost_usd, bool) and math.isfinite(cost_usd) and cost_usd > 0.0:
        state.spent_cost_usd = round(state.spent_cost_usd + float(cost_usd), 8)
        if state.reserve_cost_usd:
            # Equal weight to the latest measured turn and the previous forecast.
            previous = state.forecast_cost_usd or cost_usd
            state.forecast_cost_usd = round((previous + cost_usd) / 2, 8)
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
    if reason := _allocation_limit(state):
        return reason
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


def _allocation_limit(state: GoalState) -> str | None:
    if state.max_delegate_cost_usd and state.delegate_cost_usd >= state.max_delegate_cost_usd:
        return f"delegation budget reached (${state.delegate_cost_usd:g} spent)"
    if state.reserve_cost_usd and state.max_cost_usd:
        available = round(state.max_cost_usd - state.reserve_cost_usd - state.spent_cost_usd, 8)
        if available <= 0 or state.forecast_cost_usd > available:
            return f"preserving ${state.reserve_cost_usd:g} reserve (next turn estimated at ${state.forecast_cost_usd:g})"
    return None


def budget_summary(state: GoalState) -> str:
    fields = []
    if state.max_cost_usd:
        fields.append(f"${state.spent_cost_usd:g}/${state.max_cost_usd:g} estimated")
    if state.reserve_cost_usd:
        fields.append(f"${state.reserve_cost_usd:g} reserve, ${state.forecast_cost_usd:g} next turn estimate")
    if state.max_delegate_cost_usd:
        fields.append(f"${state.delegate_cost_usd:g}/${state.max_delegate_cost_usd:g} delegated")
    if state.max_elapsed_seconds:
        fields.append(f"{state.max_elapsed_seconds}s elapsed limit")
    if state.max_repeated_failures:
        fields.append(f"{state.repeated_failure_count}/{state.max_repeated_failures} repeated failures")
    return ", " + ", ".join(fields) if fields else ""


def parse_limits(arg: str) -> tuple[str, dict]:
    """Parse only the leading options, so objective text stays literal."""
    limits = {}
    options = {"--max-cost": ("max_cost_usd", float), "--max-seconds": ("max_elapsed_seconds", int),
               "--max-delegate-cost": ("max_delegate_cost_usd", float), "--reserve-cost": ("reserve_cost_usd", float),
               "--max-failures": ("max_repeated_failures", int)}
    while arg.startswith(("--max-", "--reserve-cost")):
        parts = arg.split(None, 2)
        if len(parts) != 3 or parts[0] not in options:
            raise ValueError("Expected /goal [--max-cost USD] [--reserve-cost USD] [--max-delegate-cost USD] [--max-seconds N] [--max-failures N] <objective>")
        field, convert = options[parts[0]]
        value = convert(parts[1])
        if field in limits or value <= 0 or (convert is float and not math.isfinite(value)):
            raise ValueError(f"{parts[0]} requires a single positive finite value")
        limits[field] = value
        arg = parts[2]
    return arg, limits


@dataclass
class _GoalTarget:
    """One mutable destination shared by in-flight turns and detached completions."""
    session_id: str
    home: str


@dataclass
class TurnMeter:
    target: _GoalTarget
    started: float
    closed: bool = False
    delegated: float = 0.0

    def late_charge(self, cost: float, failure: str | None) -> bool:
        """A detached worker keeps the original turn identity after the parent returns."""
        if not self.closed:
            return False
        if hermes_home_key() == self.target.home:
            _settle(self, cost, failure, None, detached=True)
        return True


def carry_goal_meter(agent: Any, old_session_id: str, *, already_migrated: bool) -> None:
    """Serialize local sidecar migration with detached completions and the turn boundary."""
    from hermes_cli.goals.manager import migrate_goal_to_session  # health: allow PLC0415 -- manager imports accounting

    with _parent_finalization_lock(agent):
        if not already_migrated and not migrate_goal_to_session(old_session_id, agent.session_id, reason="compression"):
            return
        target = getattr(agent, "_goal_meter_target", None)
        if isinstance(target, _GoalTarget) and target.home == hermes_home_key() and target.session_id == old_session_id:
            target.session_id = agent.session_id


@contextmanager
def meter_turn(agent: Any, session_id: str | None, *, manager=None):
    """Serialize the turn boundary with child rollup so every delta is charged once."""
    if not session_id or not hasattr(agent, "__dict__"):
        yield
        return
    home = hermes_home_key()
    lock = _parent_finalization_lock(agent)
    with lock:
        target = vars(agent).get("_goal_meter_target")
        if not isinstance(target, _GoalTarget) or target.session_id != session_id or target.home != home:
            target = agent._goal_meter_target = _GoalTarget(session_id, home)
        meter = TurnMeter(target, time.time())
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


def _settle(meter: TurnMeter, cost: float, failure: str | None, manager, *, detached: bool = False) -> None:
    from hermes_cli.goals.manager import GoalManager  # health: allow PLC0415 -- manager owns persistence and imports accounting

    if isinstance(manager, GoalManager) and manager.session_id == meter.target.session_id:
        mgr = manager
        mgr.refresh()
    else:
        mgr = GoalManager(meter.target.session_id)
    state = mgr.state
    if state is None or not mgr.has_goal() or state.created_at > meter.started:
        return
    with mgr.unless_replaced():
        delegated = cost if detached else meter.delegated
        state.delegate_cost_usd = round(state.delegate_cost_usd + delegated, 8)
        if detached:
            # The parent turn already supplied its forecast sample and failure status.
            state.spent_cost_usd = round(state.spent_cost_usd + cost, 8)
            if failure:
                state.record_turn_outcome(failure_signature=failure)
        else:
            state.record_turn_outcome(cost_usd=cost, failure_signature=failure)
        reason = state.autonomous_budget_exceeded()
        if reason and mgr.judges_after_turn():
            mgr.pause(reason=reason)
        else:
            mgr._save()
