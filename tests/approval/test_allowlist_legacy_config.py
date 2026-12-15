import hermes_yaml as yaml
from approval import gate as approval


def test_legacy_string_allowlist_recovers_only_string_lists(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    description = "script execution via -e/-c flag"
    for value in ([description], yaml.safe_dump([description])):
        (tmp_path / "config.yaml").write_text(yaml.safe_dump({"command_allowlist": value}))
        assert approval.load_permanent_allowlist() == {description}
        assert approval.is_approved("probe", description)
    assert "command_allowlist" in caplog.text


def test_malformed_allowlist_does_not_grant_approval(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for value in ("plain text", "[bad", {"not": "a list"}, [True, "candidate"], "[true, candidate]", 42):
        (tmp_path / "config.yaml").write_text(yaml.safe_dump({"command_allowlist": value}))
        assert approval.load_permanent_allowlist() == set()
        assert not approval.is_approved("probe", "candidate")
    assert "command_allowlist" in caplog.text


def test_save_merges_legacy_entries_as_whole_commands(monkeypatch):
    saved = []
    monkeypatch.setattr("hermes_cli.config.load_config", lambda: {"command_allowlist": "['git status', 'ls *']"})
    monkeypatch.setattr("hermes_cli.config.save_config", saved.append)
    monkeypatch.setattr(approval, "_permanent_approved", set())
    monkeypatch.setattr(approval, "_permanent_baseline_by_home", {})
    approval.save_permanent_allowlist({"pwd"})
    assert saved == [{"command_allowlist": ["git status", "ls *", "pwd"]}]
    monkeypatch.setattr("hermes_cli.config.load_config", lambda: {"command_allowlist": "bad *"})
    approval.save_permanent_allowlist({"date"})
    assert len(saved) == 1


def test_managed_config_refuses_permanent_grant(monkeypatch):
    monkeypatch.setattr("hermes_cli.config.is_managed", lambda: True)
    monkeypatch.setattr(approval, "_permanent_approved", set())
    assert approval.save_permanent_allowlist({"demo"}) is False
    assert not approval._permanent_approved
