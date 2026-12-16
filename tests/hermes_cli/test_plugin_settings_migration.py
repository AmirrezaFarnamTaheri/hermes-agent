"""Operator migrations across a plugin schema change in an isolated home."""
import pytest

from hermes_cli.config import read_user_config_raw
from hermes_cli.config_store import ConfigStore


def _install():
    store = ConfigStore.active()
    plugin = store.home / "plugins" / "demo"
    plugin.mkdir(parents=True)
    (plugin / "plugin.yaml").write_text(
        "name: demo\nconfig_schema:\n  endpoint: {type: str, required: true}\n", encoding="utf-8")
    store.set_key("plugins.entries.demo.config", {"url": "${DEMO_URL}"})
    return store


def test_preview_apply_and_backup_preserve_literal_references(hermes_home):
    from hermes_cli.plugin_settings.migration import migrate

    store = _install()
    before = store.config_path.read_bytes()
    assert migrate("demo", ["url=endpoint"], apply=False) is None
    assert store.config_path.read_bytes() == before
    backup = migrate("demo", ["url=endpoint"], apply=True)
    assert backup.read_bytes() == before
    assert read_user_config_raw()["plugins"]["entries"]["demo"] == {"settings": {"endpoint": "${DEMO_URL}"}}


def test_migration_rejects_missing_keys_collision_and_invalid_schema(hermes_home):
    from hermes_cli.plugin_settings.migration import migrate

    store = _install()
    store.set_key("plugins.entries.demo.config.other", 3)
    before = store.config_path.read_bytes()
    for change in ["missing=endpoint", "url=other", "other=endpoint", "url=bad.path"]:
        with pytest.raises(ValueError):
            migrate("demo", [change], apply=True)
        assert store.config_path.read_bytes() == before


def test_concurrent_settings_edit_wins_over_migration(hermes_home, monkeypatch):
    from hermes_cli.config_backend import ConfigVersionConflictError
    from hermes_cli.plugin_settings import migration

    store = _install()
    backup = migration.backup_config

    def edit_after_backup(path, reason):
        saved = backup(path, reason)
        store.set_key("plugins.entries.demo.config.url", "newer")
        return saved

    monkeypatch.setattr(migration, "backup_config", edit_after_backup)
    with pytest.raises(ConfigVersionConflictError):
        migration.migrate("demo", ["url=endpoint"], apply=True)
    assert read_user_config_raw()["plugins"]["entries"]["demo"] == {"config": {"url": "newer"}}


@pytest.mark.parametrize("legacy", [True, False])
def test_rollback_preserves_other_preferences_and_refuses_drift(hermes_home, legacy):
    from hermes_cli.plugin_settings.migration import migrate

    store = _install()
    if not legacy:
        store.set_key("plugins.entries.demo", {"settings": {"url": "${DEMO_URL}"}})
    backup = migrate("demo", ["url=endpoint"], apply=True)
    store.set_key("plugins.entries.demo.enabled", False)
    assert migrate("demo", ["url=endpoint"], rollback=backup) is None
    store.set_key("plugins.entries.demo.settings.endpoint", "operator edit")
    with pytest.raises(ValueError, match="changed"):
        migrate("demo", ["url=endpoint"], rollback=backup, apply=True)
    store.set_key("plugins.entries.demo.settings.endpoint", "${DEMO_URL}")
    safety = migrate("demo", ["url=endpoint"], rollback=backup, apply=True)
    assert safety.exists()
    assert read_user_config_raw()["plugins"]["entries"]["demo"] == {
        "enabled": False, "config" if legacy else "settings": {"url": "${DEMO_URL}"},
    }


def test_rollback_requires_local_migration_backup(hermes_home, tmp_path):
    from hermes_cli.plugin_settings.migration import migrate

    store = _install()
    backup = migrate("demo", ["url=endpoint"], apply=True)
    copy = tmp_path / backup.name
    copy.write_bytes(backup.read_bytes())
    before = store.config_path.read_bytes()
    with pytest.raises(ValueError, match="backup"):
        migrate("demo", ["url=endpoint"], rollback=copy, apply=True)
    assert store.config_path.read_bytes() == before


def test_cli_rollback_refuses_type_changed_since_migration(hermes_home, monkeypatch, capsys):
    import sys
    from hermes_cli.plugin_settings.migration import main, migrate

    store = _install()
    store.set_key("plugins.entries.demo.config.enabled", True)
    backup = migrate("demo", ["url=endpoint"], apply=True)
    store.set_key("plugins.entries.demo.settings.enabled", 1)
    monkeypatch.setattr(sys, "argv", ["migration", "demo", "--rollback", str(backup), "--rename", "url=endpoint", "--apply"])
    with pytest.raises(SystemExit) as rejected:
        main()
    assert rejected.value.code == 2
    assert "changed since migration" in capsys.readouterr().err
    assert type(read_user_config_raw()["plugins"]["entries"]["demo"]["settings"]["enabled"]) is int


def test_repeated_migration_after_rollback_reuses_verified_backup(hermes_home):
    from hermes_cli.plugin_settings.migration import migrate

    store = _install()
    moves = ["url=endpoint"]
    original = migrate("demo", moves, apply=True)
    migrate("demo", moves, rollback=original, apply=True)
    before = store.config_path.read_bytes()
    backup = migrate("demo", moves, apply=True)
    assert backup.read_bytes() == before
    assert read_user_config_raw()["plugins"]["entries"]["demo"]["settings"]["endpoint"] == "${DEMO_URL}"
