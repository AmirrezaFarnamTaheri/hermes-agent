from utils.git import run_git
from agent.runtime_scope import bind_profile_scope
from hermes_cli.project_memory import project_command


def test_project_notes_isolate_and_require_matching_revision(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for root in (a, b):
        (root / ".git").mkdir(parents=True)
    (a / "child").mkdir()
    first = project_command(a, ["set", "runtime", "new", "python"]).split()[-1]
    assert "python" in project_command(a / "child", [])
    assert "python" not in project_command(b, [])
    with bind_profile_scope(b, hydrate_secrets=False):
        assert "python" not in project_command(a, [])
    assert "Conflict" in project_command(a, ["set", "runtime", "new", "other"])
    second = project_command(a, ["set", "runtime", first, "node"]).split()[-1]
    assert "Conflict" in project_command(a, ["undo", "runtime", first])
    current = project_command(a, ["undo", "runtime", second]).split()[-1]
    assert "python" in project_command(a, [])
    assert "Forgot" in project_command(a, ["forget", "runtime", current])
    assert project_command(a, []) == "No project notes."


def test_recall_is_opt_in_and_does_not_follow_edits_or_undo(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from agent.turn_context import _memory_turn_start_and_prefetch
    from hermes_cli.project_memory import project_recall

    (tmp_path / ".git").mkdir()
    monkeypatch.setattr("agent.runtime_cwd.resolve_agent_cwd", lambda: tmp_path)
    agent = SimpleNamespace(platform="cli", _delegate_depth=0, _memory_store=True, _memory_enabled=True, _memory_manager=None)
    rev = project_command(tmp_path, ["set", "runtime", "new", "python"]).split()[-1]
    assert not project_recall(tmp_path)
    rev = project_command(tmp_path, ["share", "runtime", rev]).split()[-1]
    assert "python" in _memory_turn_start_and_prefetch(agent, "help", None, "")
    agent.platform = "telegram"
    assert not _memory_turn_start_and_prefetch(agent, "help", None, "")
    with bind_profile_scope(tmp_path / "other", hydrate_secrets=False):
        assert not project_recall(tmp_path)
    rev = project_command(tmp_path, ["set", "runtime", rev, "node"]).split()[-1]
    assert not project_recall(tmp_path)
    project_command(tmp_path, ["undo", "runtime", rev])
    assert not project_recall(tmp_path)


def test_expiring_share_stops_recall_without_losing_private_note(tmp_path, monkeypatch):
    from hermes_cli.project_memory import project_recall

    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("hermes_cli.project_memory.time.time", lambda: 100)
    rev = project_command(tmp_path, ["set", "runtime", "new", "python"]).split()[-1]
    assert "error" in project_command(tmp_path, ["share", "runtime", rev, "0"])
    rev = project_command(tmp_path, ["share", "runtime", rev, "1"]).split()[-1]
    assert "python" in project_recall(tmp_path)
    monkeypatch.setattr("hermes_cli.project_memory.time.time", lambda: 86500)
    assert project_recall(tmp_path) == ""
    listing = project_command(tmp_path, [])
    assert "shared" not in listing and rev in listing and "python" in listing


def test_provenance_multistep_undo_supersede_hints_and_prune(tmp_path, monkeypatch):
    from hermes_cli.project_memory import project_recall

    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    clock = [100]
    monkeypatch.setattr("hermes_cli.project_memory.time.time", lambda: clock[0])

    r1_msg = project_command(tmp_path, ["set", "db.host", "new", "--source=docs", "--confidence=high", "localhost"])
    r1 = r1_msg.split()[-1]
    assert "source=docs" in project_command(tmp_path, []) and "confidence=high" in project_command(tmp_path, [])

    sib_msg = project_command(tmp_path, ["set", "db.port", "new", "5432"])
    assert "related keys: db.host" in sib_msg

    r2_msg = project_command(tmp_path, ["set", "db.host", r1, "staging.db"])
    r2 = r2_msg.split()[-1]
    assert f"supersedes {r1}" in r2_msg
    r3 = project_command(tmp_path, ["set", "db.host", r2, "prod.db"]).split()[-1]

    # Undo steps back through bounded multi-step history without leaking into project_recall.
    u1 = project_command(tmp_path, ["undo", "db.host", r3]).split()[-1]
    assert "staging.db" in project_command(tmp_path, [])
    project_command(tmp_path, ["undo", "db.host", u1])
    assert "localhost" in project_command(tmp_path, [])
    assert "source=docs" in project_command(tmp_path, [])
    assert "confidence=high" in project_command(tmp_path, [])

    # Share then prune expired shares cleanly without dropping private facts.
    port_rev = sib_msg.split()[-1]
    project_command(tmp_path, ["share", "db.port", port_rev, "1"])
    clock[0] = 90000
    assert "Pruned 1" in project_command(tmp_path, ["prune"])
    assert project_recall(tmp_path) == ""
    assert "5432" in project_command(tmp_path, [])


def test_normalized_keys_prevent_competing_revisions_and_explain_history(tmp_path):
    from hermes_cli.project_memory import project_recall

    (tmp_path / ".git").mkdir()
    first = project_command(tmp_path, ["set", "DB.host", "new", "--source=docs", "initial"]).split()[-1]
    assert "Conflict" in project_command(tmp_path, ["set", "db_host", "new", "duplicate"])
    second = project_command(tmp_path, ["set", "db-host", first, "replacement"]).split()[-1]
    explanation = project_command(tmp_path, ["why", "db.host"])
    assert first in explanation and second in explanation and "private" in explanation
    assert "initial" not in explanation
    project_command(tmp_path, ["undo", "DB.host", second])
    assert "source=docs" in project_command(tmp_path, ["why", "db.host"])
    assert not project_recall(tmp_path)


def test_history_pressure_keeps_unrelated_shared_notes_recallable(tmp_path, monkeypatch):
    from hermes_cli import project_memory as notes

    (tmp_path / ".git").mkdir()
    rev = project_command(tmp_path, ["set", "shared", "new", "visible"]).split()[-1]
    project_command(tmp_path, ["share", "shared", rev])
    monkeypatch.setattr(notes, "_MAX_PROJECT_BYTES", 5000)
    current = "new"
    for n in range(7):
        result = project_command(tmp_path, ["set", "large", current, str(n) + "x" * 999])
        assert "error" not in result
        current = result.split()[-1]
    assert "visible" in notes.project_recall(tmp_path)


def test_share_at_head_tracks_real_commits_and_fails_closed(tmp_path):
    from hermes_cli.project_memory import project_recall

    def git(*args):
        result = run_git(list(args), cwd=tmp_path, env=None, timeout=15)
        assert result.returncode == 0, result.stderr

    git("init", "-q")
    rev = project_command(tmp_path, ["set", "build", "new", "use make"]).split()[-1]
    assert "commit" in project_command(tmp_path, ["share", "build", rev, "--at-head"])
    assert not project_recall(tmp_path)
    for msg in ("first", "second"):
        git("-c", "user.name=test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false",
            "commit", "--allow-empty", "-qm", msg)
        if msg == "first":
            rev = project_command(tmp_path, ["share", "build", rev, "7", "--at-head"]).split()[-1]
            assert "use make" in project_recall(tmp_path)
    assert not project_recall(tmp_path)
    assert "stale" in project_command(tmp_path, ["why", "build"])
    assert "stale" in project_command(tmp_path, ["list"])
    git("checkout", "-q", "--orphan", "new-branch")
    assert not project_recall(tmp_path)
    assert "stale" in project_command(tmp_path, ["why", "build"])
    assert "share build" in project_command(tmp_path, ["share", "build", rev])
    assert "use make" in project_recall(tmp_path)


def test_conflicting_legacy_spellings_are_withheld_until_resolved(tmp_path):
    import json
    from hermes_cli.project_memory import _file, project_recall

    (tmp_path / ".git").mkdir()
    path = _file(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    records = {key: dict(value=value, revision=key, shared=True, observed=123) for key, value in
               (("DB.host", "alpha"), ("db_host", "beta"), ("language", "python"))}
    path.write_text(json.dumps(records), encoding="utf-8")
    recalled = project_recall(tmp_path)
    assert "python" in recalled and "alpha" not in recalled and "beta" not in recalled
    assert "conflict" in project_command(tmp_path, ["why", "db_host"]).lower()
    assert "conflict" in project_command(tmp_path, ["list"]).lower()
    project_command(tmp_path, ["unshare", "DB.host", "DB.host"])
    assert "beta" in project_recall(tmp_path)
