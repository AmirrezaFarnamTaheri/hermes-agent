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
    agent = SimpleNamespace(platform="cli", _memory_store=True, _memory_enabled=True, _memory_manager=None)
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
