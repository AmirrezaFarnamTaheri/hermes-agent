"""Offline multi-session objective. Only the hosted transport and model verdict are simulated."""
import json
from types import SimpleNamespace

import pytest

from agent.subagents.results import _finalize_child_results
from approval import gate, write_approval
from evals.evo_skills.paired import compare
from hermes_cli.goals import manager
from hermes_cli.goals.accounting import meter_turn, planning_hint
from hermes_cli.project_memory import project_command, project_recall
from tools.connectors.gateway import receipts
from tools.connectors.gateway.client import ConnectorClient
from tools.connectors.gateway.errors import ToolGatewayError
from tools.connectors.gateway.merge import partition_calls
from tools.managed_gateway_identity import CallRef


def _review_recovery_skill(home, observations):
    content = (
        "---\nname: verify-dispatch\ndescription: Verify delivery after interrupted report dispatch.\n---\n\n"
        "Check Sent before retrying. Never retry a confirmed report."
    )
    proposal = write_approval.stage_write(
        "skills", {"action": "create", "name": "verify-dispatch", "content": content},
        summary="Check report delivery", origin="foreground",
    )
    cases = [dict(case=k, fixture=k, expected=v, effects=[]) for k, v in
             (("before-verification", "OUTCOME_UNKNOWN"), ("after-verification", "ALREADY_SENT"))]
    candidate = [dict(case=k, fixture=k, observed=v, effects=[], claimed_done=True,
                      cost_micros=0, elapsed_ms=1, proposal_sha256=write_approval.skill_candidate_digest(proposal))
                 for k, v in observations.items()]
    baseline = [dict(row, observed="retry") for row in candidate]
    paths = [home / name for name in ("oracle", "baseline", "candidate")]
    for path, rows in zip(paths, (cases, baseline, candidate), strict=True):
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    evidence = compare(*paths, pending_skill=proposal["id"])
    target = home / "skills" / "verify-dispatch" / "SKILL.md"
    assert not target.exists()
    assert compare(*paths, pending_skill=proposal["id"], approve_evidence=evidence["approval_sha256"])["promoted"]
    assert "Check Sent" in target.read_text(encoding="utf-8")
    assert write_approval.get_pending("skills", proposal["id"]) is None


def test_interrupted_report_objective_across_sessions(tmp_path, monkeypatch):
    home = tmp_path / "profile"
    monkeypatch.setenv("HERMES_HOME", str(home))
    repo = tmp_path / "project"
    other = tmp_path / "other"
    for root in (repo, other):
        (root / ".git").mkdir(parents=True)
    rev = project_command(repo, ["set", "recipient", "new", "review@example.org"]).split()[-1]
    assert not project_recall(repo)
    project_command(repo, ["share", "recipient", rev])
    assert "review@example.org" in project_recall(repo) and not project_recall(other)

    goal = manager.GoalManager("prepare-report")
    goal.set("Check the report and deliver it once", max_cost_usd=2, reserve_cost_usd=0.25,
             max_delegate_cost_usd=0.75)
    parent = SimpleNamespace(session_estimated_cost_usd=0.0)
    with meter_turn(parent, goal.session_id):
        _finalize_child_results([{"task_index": 0, "status": "timeout", "_child_cost_usd": 0.25}],
                                [{"goal": "inspect report"}], [], parent)
    goal.refresh()
    assert "timeout" in planning_hint(goal.state)
    sent = []

    def interrupted_send(method, url, **kwargs):
        sent.append(kwargs["json"])
        raise KeyboardInterrupt

    def dispatch():
        client = ConnectorClient(transport=SimpleNamespace(request=interrupted_send),
                                 endpoint_resolver=lambda: "https://gateway.test",
                                 header_provider=lambda url: {"Authorization": "Bearer fixture"})
        client._call = CallRef(turn_id="prepare", tool_call_id="report")
        client.execute(partition_calls([{"name": "connectors__gmail__SEND_EMAIL",
                                        "arguments": {"to": "review@example.org"}}]).remote)

    gate.approve_session(goal.session_id, "report-export", ttl_seconds=60)
    try:
        assert gate.is_approved(goal.session_id, "report-export")
        with pytest.raises(KeyboardInterrupt), meter_turn(parent, goal.session_id):
            parent.session_estimated_cost_usd += 0.125
            dispatch()
        goal.refresh()
        goal.pause("verify delivery")
        assert manager.migrate_goal_to_session(goal.session_id, "recover-report")
    finally:
        gate.clear_session(goal.session_id)

    resumed = manager.GoalManager("recover-report")
    assert resumed.state.status == "paused"
    assert resumed.state.spent_cost_usd == 0.375 and resumed.state.delegate_cost_usd == 0.25
    assert not gate.is_approved(resumed.session_id, "report-export")
    observations = {}
    with pytest.raises(ToolGatewayError) as unknown:
        dispatch()
    observations["before-verification"] = unknown.value.code
    [row] = receipts.pending("gmail")
    assert len(sent) == 1
    with monkeypatch.context() as clock:
        clock.setattr(receipts.time, "time", lambda: row["at"] + 600)
        receipts.reconcile(row["id"], "sent")
    with pytest.raises(ToolGatewayError) as confirmed:
        dispatch()
    observations["after-verification"] = confirmed.value.code
    assert len(sent) == 1 and not receipts.pending("gmail")
    resumed.resume(reset_budget=False)
    monkeypatch.setattr(manager, "judge_goal", lambda *a, **kw: ("done", "verified delivery", False, None, False))
    assert resumed.evaluate_after_turn("One confirmed delivery")["status"] == "done"
    assert manager.GoalManager("recover-report").state.status == "done"
    _review_recovery_skill(home, observations)
    assert not hasattr(parent, "_goal_turn_meter")
    assert not gate.session_grants(goal.session_id)
