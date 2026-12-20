"""Tests for GoalState autonomous recovery budget tracking and escalation triggers."""

from hermes_cli.goals.manager import GoalState


def test_goal_state_autonomous_budgets_roundtrip_and_escalate():
    state = GoalState(
        goal="Ship clean fix",
        blocker_since=87.0,
        blocker_seq=7,
        blocker_verify_pending=True,
        criteria_initialized=True,
        evidence={"check": ["done", "passed"]},
        created_at=100.0,
        max_cost_usd=0.50,
        max_elapsed_seconds=600,
        max_repeated_failures=3,
    )
    assert state.autonomous_budget_exceeded(now=200.0) is None

    state.record_turn_outcome(cost_usd=0.20, failure_signature="dns_timeout")
    state.record_turn_outcome(cost_usd=0.10, failure_signature="dns_timeout")
    assert state.repeated_failure_count == 2
    assert state.autonomous_budget_exceeded(now=200.0) is None

    # Different failure signature resets streak, but accumulated cost persists.
    state.record_turn_outcome(cost_usd=0.05, failure_signature="429_quota")
    assert state.repeated_failure_count == 1
    assert state.autonomous_budget_exceeded(now=200.0) is None

    # Roundtrip preserves all autonomous budget fields.
    from session_rules.automation import GoalState as CompressionGoalState
    compressed = CompressionGoalState.from_json(state.to_json())
    restored = GoalState.from_json(compressed.to_json())
    assert restored == state
    assert restored.max_cost_usd == 0.50
    assert restored.spent_cost_usd == 0.35
    assert restored.max_elapsed_seconds == 600
    assert restored.max_repeated_failures == 3
    assert restored.repeated_failure_count == 1
    assert restored.last_failure_fingerprint == "429_quota"

    # Trigger repeated-failure limit.
    restored.record_turn_outcome(cost_usd=0.01, failure_signature="429_quota")
    restored.record_turn_outcome(cost_usd=0.01, failure_signature="429_quota")
    reason = restored.autonomous_budget_exceeded(now=200.0)
    assert reason and "repeated failure" in reason

    # Elapsed budget trigger.
    restored.record_turn_outcome(cost_usd=0.0, failure_signature=None)
    assert "elapsed budget" in (restored.autonomous_budget_exceeded(now=700.0) or "")

    # Cost budget trigger.
    restored.record_turn_outcome(cost_usd=0.20)
    assert "cost budget" in (restored.autonomous_budget_exceeded(now=200.0) or "")


def test_forecast_reserves_verification_after_compression():
    from hermes_cli.goals.accounting import parse_limits
    from session_rules.automation import GoalState as Compressed

    objective, limits = parse_limits("--max-cost 1 --reserve-cost 0.2 --max-delegate-cost 0.4 review")
    state = GoalState(goal=objective, **limits)
    state.record_turn_outcome(cost_usd=0.2)
    assert state.autonomous_budget_exceeded() is None
    state.record_turn_outcome(cost_usd=0.4)
    state = GoalState.from_json(Compressed.from_json(state.to_json()).to_json())
    assert state.forecast_cost_usd == 0.3
    assert state.max_delegate_cost_usd == 0.4
    assert "reserve" in state.autonomous_budget_exceeded()
