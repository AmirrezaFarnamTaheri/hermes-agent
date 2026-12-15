"""Config cache invalidation across file creation and removal."""
from hermes_cli import config as config_mod


def test_config_absent_yaml_cache_and_invalidation(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    config_mod._LOAD_CONFIG_CACHE.clear()
    config_mod._RAW_CONFIG_CACHE.clear()

    first = config_mod.load_config()
    second = config_mod.load_config_readonly()
    assert isinstance(first, config_mod.EmptyConfigRead)
    assert str(tmp_path / "config.yaml") in config_mod._LOAD_CONFIG_CACHE
    assert second is config_mod.load_config_readonly()

    # Mutating cloned result must never corrupt cached readonly view
    first["terminal"]["backend"] = "mutated-backend"
    assert config_mod.load_config_readonly()["terminal"]["backend"] != "mutated-backend"

    # Creating, updating, and removing config.yaml invalidates immediately
    cfg = tmp_path / "config.yaml"
    cfg.write_text("model:\n  default: custom-v1\n", encoding="utf-8")
    assert config_mod.load_config()["model"]["default"] == "custom-v1"
    cfg.write_text("model:\n  default: custom-v2-longer\n", encoding="utf-8")
    assert config_mod.load_config()["model"]["default"] == "custom-v2-longer"
    cfg.unlink()
    re_absent = config_mod.load_config()
    assert isinstance(re_absent, config_mod.EmptyConfigRead)


def test_save_then_delete_resets_last_good_even_without_intermediate_read(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    initial = config_mod.load_config()
    before = initial["terminal"]["backend"]
    initial["terminal"]["backend"] = "temporary-backend"
    config_mod.save_config(initial)
    path = tmp_path / "config.yaml"
    path.unlink()
    assert config_mod.load_config()["terminal"]["backend"] == before
    path.write_text("model: [", encoding="utf-8")
    assert config_mod.load_config()["terminal"]["backend"] == before
