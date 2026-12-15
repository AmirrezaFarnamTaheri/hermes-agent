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
