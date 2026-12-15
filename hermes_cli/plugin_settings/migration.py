"""Preview and apply explicit config key moves without running plugin code."""
from __future__ import annotations

import argparse
from pathlib import Path
import re

from hermes_cli.config import is_managed, read_user_config_raw
from hermes_cli.config_backups import backup_config
from hermes_cli.config_store import ConfigStore
from hermes_cli.plugins_auto_update import plugin_update_lock
from hermes_cli.plugins_cmd import PluginOperationError, _check_manifest_version, _sanitize_plugin_name
from hermes_cli.plugins_cmd_install import _read_manifest_for_install
from hermes_cli.plugins_manifest import validate_config_schema


def _key(name: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        raise ValueError("Expected a single key using letters, digits, hyphens or underscores.")
    return name


def _changes(name: str, entry: dict, moves: list[str], schema: dict) -> tuple[dict, list[str]]:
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
        return {prefix + "settings": result}, [prefix + "config"]
    return sets, removes


def migrate(name: str, moves: list[str], *, apply: bool = False) -> Path | None:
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
        raw = read_user_config_raw(store.config_path)
        entry = raw.get("plugins", {}).get("entries", {}).get(name)
        sets, removes = _changes(name, entry, moves, manifest.get("config_schema", {}))
        if not apply:
            return None
        backup = backup_config(store.config_path, "plugin-migration")
        if not backup:
            raise ValueError("No fresh config backup available. Check backups and profile permissions.")
        store.patch_keys(set_keys=sets, unset_keys=removes, expected_version=version)
        return backup


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--rename", action="append", default=[], metavar="OLD=NEW")
    parser.add_argument("--apply", action="store_true", help="Back up and write the reviewed moves.")
    args = parser.parse_args()
    try:
        backup = migrate(args.name, args.rename, apply=args.apply)
    except (ValueError, PluginOperationError) as exc:
        parser.error(str(exc))
    print(f"Saved settings. Backup at {backup}" if backup else "Settings validated. Review moves before --apply.")


if __name__ == "__main__":
    main()
