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
