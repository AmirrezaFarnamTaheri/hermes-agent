"""Preview and apply explicit config key moves without running plugin code."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from hermes_cli.config import is_managed, read_user_config_raw
from hermes_cli.config_backend import ConfigWriteError, supports_file_tooling
from hermes_cli.config_backups import backup_config, list_config_backups
from hermes_cli.config_store import ConfigStore
from hermes_cli.plugins_auto_update import plugin_update_lock
from hermes_cli.plugins_cmd import PluginOperationError, _check_manifest_version, _sanitize_plugin_name
from hermes_cli.plugins_cmd_install import _read_manifest_for_install
from hermes_cli.plugins_manifest import validate_config_schema


def _key(name: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise ValueError("Expected a single key using letters, digits, hyphens or underscores.")
    return name


def _changes(name: str, entry: dict, moves: list[str], schema: dict) -> tuple[dict, list[str], dict]:
    if not isinstance(entry, dict) or ("settings" in entry and "config" in entry):
        raise ValueError("Missing or ambiguous plugin entry.")
    legacy = "config" in entry
    settings = entry.get("config" if legacy else "settings")
    if not isinstance(settings, dict) or not (legacy or moves):
        raise ValueError("No settings to migrate.")
    result = dict(settings)
    prefix = f"plugins.entries.{name}."
    sets = {}
    removes = []
    for move in moves:
        source, _, dest = move.partition("=")
        if _key(source) not in settings or source not in result or _key(dest) in result or dest in settings:
            raise ValueError("Missing source or occupied destination.")
        result[dest] = result.pop(source)
        sets[prefix + "settings." + dest] = result[dest]
        removes.append(prefix + "settings." + source)
    if validate_config_schema(name, schema, result):
        raise ValueError("Proposed settings do not match the installed plugin schema.")
    if legacy:
        return {prefix + "settings": result}, [prefix + "config"], result
    return sets, removes, result


def _entry(path: Path, name: str) -> dict:
    value = read_user_config_raw(path)
    for key in ("plugins", "entries", name):
        value = value.get(key)
        if not isinstance(value, dict):
            raise ValueError("Missing or invalid plugin settings entry.")
    return value


def _reverse(store: ConfigStore, name: str, entry: dict, moves: list[str], backup: Path) -> tuple[dict, list[str]]:
    """Only undo the declared transformation when the same settings are still in place."""
    source = backup.absolute()
    if (not supports_file_tooling() or source.is_symlink()
            or source not in list_config_backups(store.config_path, "plugin-migration")):
        raise ValueError("Expected a migration backup from the active profile.")
    saved = _entry(source, name)
    _, _, migrated = _changes(name, saved, moves, {})
    # YAML true and 1 compare equal in Python but may carry different plugin authority.
    if "config" in entry or json.dumps(entry.get("settings"), sort_keys=True) != json.dumps(migrated, sort_keys=True):
        raise ValueError("Plugin settings changed since migration or the selected key moves do not match.")
    prefix = f"plugins.entries.{name}."
    if "config" in saved:
        return {prefix + "config": saved["config"]}, [prefix + "settings"]
    inverse = ["=".join(reversed(move.split("="))) for move in moves]
    sets, removes, _ = _changes(name, entry, inverse, {})
    return sets, removes


def _verified_backup(path: Path, reason: str) -> Path:
    """The backup owner deduplicates identical copies across rollback and reapply."""
    saved = backup_config(path, reason)
    if saved is not None:
        return saved
    if supports_file_tooling():
        existing = list_config_backups(path, reason)
        if existing and not existing[0].is_symlink():
            if existing[0].read_bytes() == path.read_bytes():  # config-reader: ok — compare exact local backup bytes
                return existing[0]
    raise ValueError("No matching config backup available. Check backups and profile permissions.")


def migrate(name: str, moves: list[str], *, apply: bool = False, rollback: Path | None = None) -> Path | None:
    """Migrate only explicit user settings, preserving literal environment references."""
    store = ConfigStore.active()
    target = _sanitize_plugin_name(_key(name), store.home / "plugins")
    if target.name != name or not target.is_dir() or is_managed():
        raise ValueError("Requires an installed plugin in a writable profile.")
    with plugin_update_lock(target):
        manifest = _read_manifest_for_install(target)
        if manifest.get("name") != name:
            raise ValueError("Expected a matching installed native plugin manifest.")
        _check_manifest_version(manifest, name)
        version = store.cas_version()
        entry = _entry(store.config_path, name)
        if rollback is None:
            sets, removes, _ = _changes(name, entry, moves, manifest.get("config_schema", {}))
        else:
            sets, removes = _reverse(store, name, entry, moves, rollback)
        if not apply:
            return None
        backup = _verified_backup(store.config_path, "plugin-migration" if rollback is None else "plugin-rollback")
        store.patch_keys(set_keys=sets, unset_keys=removes, expected_version=version)
        return backup


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--rename", action="append", default=[], metavar="OLD=NEW")
    parser.add_argument("--rollback", type=Path, metavar="BACKUP", help="Reverse the original moves from a profile backup.")
    parser.add_argument("--apply", action="store_true", help="Back up and write the reviewed moves.")
    args = parser.parse_args()
    try:
        backup = migrate(args.name, args.rename, apply=args.apply, rollback=args.rollback)
    except (ValueError, ConfigWriteError, PluginOperationError) as exc:
        parser.error(str(exc))
    print(f"Saved settings. Backup at {backup}" if backup else "Settings validated. Review moves before --apply.")


if __name__ == "__main__":
    main()
