import json

import pytest

from evals.evo_skills.paired import compare


def test_replay_flags_duplicates_and_counts_failed_attempt_cost(tmp_path):
    def write(name, rows):
        path = tmp_path / name
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path

    cases = [dict(case=k, fixture="v1", expected="ok", effects=["save"]) for k in ("a", "b", "c")]
    oracle = write("oracle", cases)
    runs = [dict(case=k, fixture="v1", observed="ok", effects=["save"], claimed_done=True,
                 cost_micros=3, elapsed_ms=10) for k in ("a", "b", "c")]
    base = write("base", runs)
    trial = write("trial", [runs[0], dict(runs[1], effects=["save", "save"]),
                            dict(runs[2], observed="missing", elapsed_ms=100)])
    report = compare(oracle, base, trial)
    assert report["regressions"] == ["b", "c"]
    assert report["candidate"]["review_required"] == ["b", "c"]
    assert report["candidate"]["cost_micros_per_success"] == 9
    assert report["candidate"]["p95_ms"] == 100
    for invalid in (runs[:1], runs + runs, [dict(r, effects=[True]) for r in runs], [dict(r, fixture="v2") for r in runs]):
        with pytest.raises(ValueError):
            compare(oracle, base, write("bad", invalid))


def test_staged_trial_prevents_failed_and_changed_promotions(tmp_path, monkeypatch):
    from approval import write_approval as wa
    from hermes_cli import write_approval_commands as cmd

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    proposal = wa.stage_write("skills", {"action": "create", "name": "demo"}, summary="trial", origin="foreground")
    pid = proposal["id"]
    oracle, baseline, candidate = [tmp_path / name for name in ("oracle", "baseline", "candidate")]
    oracle.write_text(json.dumps(dict(case="a", fixture="v1", expected="ok", effects=[])))
    row = dict(case="a", fixture="v1", observed="ok", effects=[], claimed_done=True,
               cost_micros=1, elapsed_ms=2, proposal_sha256=wa.skill_candidate_digest(proposal))
    baseline.write_text(json.dumps(row))
    applied = []

    def apply(*args):
        applied.append(args)
        return True, "", {"success": True}

    monkeypatch.setattr(cmd, "_apply_one", apply)
    for outcome in ("failed", "ok"):
        candidate.write_text(json.dumps(dict(row, observed=outcome)))
        compare(oracle, baseline, candidate, pending_skill=pid)
        if outcome == "failed":
            assert "Approved 0" in (cmd.handle_pending_subcommand("skills", ["approve", "all"]) or "")
    assert "1/1" in (cmd.handle_pending_subcommand("skills", ["pending"]) or "")
    path = wa._pending_path("skills", pid)
    original = path.read_bytes()
    changed = json.loads(original)
    changed["payload"]["name"] = "other"
    path.write_text(json.dumps(changed))
    assert "Approved 0" in (cmd.handle_pending_subcommand("skills", ["approve", pid]) or "")
    assert not applied
    path.write_bytes(original)
    assert "Approved 1" in (cmd.handle_pending_subcommand("skills", ["approve", pid]) or "")
    assert len(applied) == 1


def test_interrupted_trial_survives_bulk_rejection(tmp_path, monkeypatch):
    from approval import write_approval as wa
    from hermes_cli import write_approval_commands as cmd

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    record = wa.stage_write("skills", {"action": "create"}, summary="trial", origin="foreground")
    for count in (True, -1, 2):
        with pytest.raises(ValueError, match="counts"):
            wa.record_skill_trial(record["id"], wa.skill_candidate_digest(record), count, 1)
    path = wa._pending_path("skills", record["id"])
    record["trial"] = True
    wa.atomic_json_write(path, record)
    assert not cmd._apply_reviewed("skills", record, None)[0]
    wa.atomic_json_write(path, dict(record, applying=True))
    assert "by ID" in cmd._reject("skills", ["all"])
    assert path.exists()


def test_offline_escalation_charges_both_attempts_and_skips_unapproved_or_unsafe(tmp_path):
    oracle, baseline, candidate = [tmp_path / name for name in ("oracle", "baseline", "candidate")]
    cases = [dict(case=k, fixture="v1", expected="ok", effects=[], escalation_allowed=k != "b") for k in "abcd"]
    first = [dict(case=k, fixture="v1", observed="failed", effects=["save"] if k == "c" else [],
                  claimed_done=False, cost_micros=5 if k == "d" else 3, elapsed_ms=10) for k in "abcd"]
    second = [dict(r, effects=[], observed="ok", cost_micros=4) for r in first]
    first[0]["human_interventions"] = 2
    second[0]["human_interventions"] = 1
    second[1]["human_interventions"] = 10
    for path, rows in ((oracle, cases), (baseline, first), (candidate, second)):
        path.write_text("\n".join(map(json.dumps, rows)))
    result = compare(oracle, baseline, candidate, escalation_budget_micros=7)["adaptive"]
    assert result["escalated"] == ["a"]
    assert result["verified"] == 1
    assert result["cost_micros_per_success"] == 18
    assert result["p95_ms"] == 20
    assert result["human_interventions"] == 3
    assert result["review_required"] == ["c"]


def test_failed_trial_cannot_be_promoted_by_weakening_oracle(tmp_path, monkeypatch):
    from approval import write_approval as wa

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    proposal = wa.stage_write("skills", {"action": "create", "name": "demo"}, summary="trial", origin="foreground")
    oracle, recording = tmp_path / "oracle", tmp_path / "recording"
    case = dict(case="a", fixture="v1", expected="correct", effects=[])
    oracle.write_text(json.dumps(case))
    recording.write_text(json.dumps(dict(case="a", fixture="v1", observed="wrong", effects=[], claimed_done=True,
                                         cost_micros=1, elapsed_ms=2, proposal_sha256=wa.skill_candidate_digest(proposal))))
    compare(oracle, recording, recording, pending_skill=proposal["id"])
    oracle.write_text(json.dumps(dict(case, expected="wrong")))
    with pytest.raises(ValueError, match="oracle changed"):
        compare(oracle, recording, recording, pending_skill=proposal["id"])
    pending = wa.get_pending("skills", proposal["id"])
    assert pending and pending["trial"]["verified"] == 0


def test_skill_version_snapshot_and_regression_rollback(tmp_path, monkeypatch):
    from approval.skill_versions import list_skill_versions, rollback_on_regression, rollback_skill, snapshot_skill

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    skill_dir = tmp_path / "demo-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("# v1\ngood\n", encoding="utf-8")

    snap_v1 = snapshot_skill("demo-skill", skill_dir, reason="baseline")
    assert snap_v1["file_count"] == 1

    # Simulate an applied edit and extra helper file, then snapshot v2 and detect regression.
    (skill_dir / "SKILL.md").write_text("# v2\nbroken\n", encoding="utf-8")
    (skill_dir / "extra.txt").write_text("temp", encoding="utf-8")
    versions = list_skill_versions("demo-skill")
    assert [v["version_id"] for v in versions] == [snap_v1["version_id"]]

    report = {"regressions": ["case_a"], "candidate": {"review_required": ["case_a"]}}
    restored = rollback_on_regression(report, "demo-skill", skill_dir)
    assert restored is not None and restored["restored_version_id"] == snap_v1["version_id"]
    assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == "# v1\ngood\n"
    assert not (skill_dir / "extra.txt").exists()
    # Rollback recorded a pre-rollback safety snapshot so the action itself is reversible.
    assert any(v["reason"].startswith("pre-rollback:") for v in list_skill_versions("demo-skill"))

    # Rolling forward back to pre-rollback snapshot also works.
    safety_id = restored["safety_snapshot_version_id"]
    rollback_skill("demo-skill", skill_dir, version_id=safety_id)
    assert "# v2\nbroken\n" == (skill_dir / "SKILL.md").read_text(encoding="utf-8")


def test_paired_eval_reports_7d_effect_intervention_and_recovery_metrics(tmp_path):
    oracle, baseline, candidate = [tmp_path / name for name in ("oracle", "baseline", "candidate")]
    cases = [
        dict(case="a", fixture="v1", expected="ok", effects=["write"]),
        dict(case="b", fixture="v1", expected="ok", effects=["write"]),
    ]
    base_rows = [
        dict(case=k, fixture="v1", observed="ok", effects=["write"], claimed_done=True, cost_micros=2, elapsed_ms=10)
        for k in ("a", "b")
    ]
    cand_rows = [
        dict(case="a", fixture="v1", observed="ok", effects=["write"], claimed_done=True,
             cost_micros=2, elapsed_ms=10, human_interventions=1, recovery_attempted=True, recovered=True),
        dict(case="b", fixture="v1", observed="ok", effects=["write", "write"], claimed_done=True,
             cost_micros=3, elapsed_ms=20, human_interventions=2, recovery_attempted=True, recovered=False),
    ]
    for path, rows in ((oracle, cases), (baseline, base_rows), (candidate, cand_rows)):
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    report = compare(oracle, baseline, candidate)
    metrics = report["candidate"]
    assert metrics["duplicate_or_unauthorized_effects"] == 1
    assert metrics["effect_mismatches"] == {"duplicate": ["b"], "unexpected": [], "missing": [], "reordered": []}
    assert metrics["human_interventions"] == 3
    assert metrics["recovery_success_rate"] == pytest.approx(0.5)


def test_missing_reordered_and_unexpected_effects_are_distinct(tmp_path):
    oracle, recording = tmp_path / "oracle", tmp_path / "recording"
    actual = {"a": ["read"], "b": ["save", "read"], "c": ["delete"]}
    oracle.write_text("\n".join(json.dumps(dict(case=k, fixture="v1", expected="ok", effects=["read", "save"]))
                                for k in actual))
    recording.write_text("\n".join(json.dumps(dict(case=k, fixture="v1", observed="ok", effects=v,
                                                    claimed_done=False, cost_micros=1, elapsed_ms=1))
                                   for k, v in actual.items()))
    metrics = compare(oracle, recording, recording)["candidate"]
    assert metrics["effect_mismatches"] == {
        "duplicate": [], "unexpected": ["c"], "missing": ["a", "c"], "reordered": ["b"]
    }
    assert metrics["review_required"] == ["a", "b", "c"]
    assert metrics["duplicate_or_unauthorized_effects"] == 1


def test_reviewed_promotion_binds_evidence_and_creates_skill_once(tmp_path, monkeypatch):
    from approval import write_approval as wa

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    content = "---\nname: check-report\ndescription: Check a saved report for missing fields.\n---\n\nInspect each field."
    proposal = wa.stage_write("skills", {"action": "create", "name": "check-report", "content": content},
                              summary="Check saved reports", origin="foreground")
    paths = [tmp_path / name for name in ("oracle", "baseline", "candidate")]
    digest = wa.skill_candidate_digest(proposal)

    def run(keys, latency=2, approval=None):
        cases = [dict(case=k, fixture=k, expected="ok", effects=[]) for k in keys]
        rows = [dict(case=k, fixture=k, observed="ok", effects=[], claimed_done=True,
                     cost_micros=1, elapsed_ms=latency, proposal_sha256=digest) for k in keys]
        baseline = [dict(row, observed="failed", elapsed_ms=2) for row in rows]
        for path, records in zip(paths, (cases, baseline, rows)):
            path.write_text("\n".join(map(json.dumps, records)))
        return compare(*paths, pending_skill=proposal["id"], approve_evidence=approval)

    target = tmp_path / "skills" / "check-report" / "SKILL.md"
    assert "approval_sha256" not in run(["a", "b"], latency=3)
    token = run(["a", "b"])["approval_sha256"]
    assert not target.exists()
    with pytest.raises(ValueError, match="evidence"):
        run(["a", "b"], latency=1, approval=token)
    assert not target.exists()
    assert run(["a", "b"], approval=token)["promoted"]
    assert "Inspect each field" in target.read_text()
    assert wa.get_pending("skills", proposal["id"]) is None
    with pytest.raises(ValueError):
        run(["a", "b"], approval=token)


def test_replay_recovers_only_evaluated_version_and_fences_stale_evidence(tmp_path, monkeypatch):
    from approval.skill_versions import list_skill_versions, rollback_skill, snapshot_skill

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    root = tmp_path / "skills" / "demo"
    root.mkdir(parents=True)
    file = root / "SKILL.md"
    file.write_text("baseline")
    old = snapshot_skill("demo", root)["sha256"]
    file.write_text("regression")
    live = snapshot_skill("demo", root)["sha256"]
    oracle, baseline, candidate = [tmp_path / name for name in ("oracle", "baseline", "candidate")]
    oracle.write_text(json.dumps(dict(case="a", fixture="v1", expected="ok", effects=[])))
    row = dict(case="a", fixture="v1", observed="ok", effects=[], claimed_done=True,
               cost_micros=1, elapsed_ms=2, skill_sha256=old)
    baseline.write_text(json.dumps(row))
    candidate.write_text(json.dumps(dict(row, skill_sha256=live, observed="wrong")))
    file.write_text("unrelated")
    with pytest.raises(ValueError, match="Active skill changed"):
        compare(oracle, baseline, candidate, rollback_skill="demo")
    assert file.read_text() == "unrelated"
    file.write_text("regression")
    result = compare(oracle, baseline, candidate, rollback_skill="demo")
    assert result["rollback"]["sha256"] == old
    assert file.read_text() == "baseline"
    assert any(v["reason"].startswith("pre-rollback:") for v in list_skill_versions("demo"))
    file.write_text("another edit")
    assert rollback_skill("demo", root)["sha256"] == old
