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
