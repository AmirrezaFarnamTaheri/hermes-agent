"""Tests for multi-account / multi-key auth CLI commands (strategy, weight, health, probe, --api-keys)."""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest

from agent.credential_pool import STRATEGY_HEALTH_AWARE, get_pool_strategy, load_pool
from hermes_cli.auth_pool_commands import (
    auth_health_command,
    auth_probe_command,
    auth_strategy_command,
    auth_weight_command,
)
from hermes_cli.subcommands.auth import build_auth_parser


def test_build_auth_parser_supports_new_load_balancing_subcommands():
    parser = argparse.ArgumentParser(prog="hermes")
    subparsers = parser.add_subparsers()
    called = {}
    build_auth_parser(subparsers, cmd_auth=lambda args: called.setdefault("args", args))

    args_add = parser.parse_args(["auth", "add", "openrouter", "--api-keys", "k1,k2", "--weight", "5"])
    assert args_add.auth_action == "add"
    assert args_add.api_keys == "k1,k2"
    assert args_add.weight == 5

    args_strat = parser.parse_args(["auth", "strategy", "openrouter", "health_aware"])
    assert args_strat.auth_action == "strategy"
    assert args_strat.strategy == "health_aware"

    args_weight = parser.parse_args(["auth", "weight", "openrouter", "1", "8"])
    assert args_weight.auth_action == "weight"
    assert args_weight.target == "1"
    assert args_weight.weight == 8

    args_health = parser.parse_args(["auth", "health", "openrouter", "--json"])
    assert args_health.auth_action == "health"
    assert args_health.json is True

    args_probe = parser.parse_args(["auth", "probe", "openrouter", "1"])
    assert args_probe.auth_action == "probe"
    assert args_probe.target == "1"


def test_auth_add_batch_strategy_weight_health_and_probe(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    for key in ("OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "hermes").mkdir(parents=True, exist_ok=True)
    (tmp_path / "hermes" / "auth.json").write_text(json.dumps({"version": 1, "providers": {}}), encoding="utf-8")

    from hermes_cli.auth_commands import auth_add_command

    auth_add_command(
        SimpleNamespace(
            provider="openrouter",
            auth_type="api-key",
            api_key=None,
            api_keys="sk-or-key-1, sk-or-key-2\nsk-or-key-1 ; sk-or-key-3",
            label="acct",
            weight=3,
            priority=None,
        )
    )
    out_add = capsys.readouterr().out
    assert "Added 3 openrouter API key credential(s)." in out_add
    assert "sk-or-key-" not in out_add

    # Second batch skips sk-or-key-2 already in pool and adds sk-or-key-4.
    auth_add_command(
        SimpleNamespace(
            provider="openrouter",
            auth_type="api-key",
            api_key=None,
            api_keys="sk-or-key-2, sk-or-key-4",
            label="acct",
            weight=3,
            priority=None,
        )
    )
    out_add_2 = capsys.readouterr().out
    assert "Added 1 openrouter API key credential(s) (1 duplicate(s) skipped)." in out_add_2
    assert "sk-or-key-" not in out_add_2

    pool = load_pool("openrouter")
    assert len(pool.entries()) == 4
    assert all(e.extra.get("weight") == 3 for e in pool.entries())

    auth_strategy_command(SimpleNamespace(provider="openrouter", strategy=STRATEGY_HEALTH_AWARE))
    assert get_pool_strategy("openrouter") == STRATEGY_HEALTH_AWARE
    capsys.readouterr()

    auth_weight_command(SimpleNamespace(provider="openrouter", target="2", weight=9))
    assert load_pool("openrouter").entries()[1].extra.get("weight") == 9
    capsys.readouterr()

    auth_health_command(SimpleNamespace(provider="openrouter", json=True))
    health_payload = json.loads(capsys.readouterr().out)
    assert health_payload["openrouter"]["strategy"] == STRATEGY_HEALTH_AWARE
    assert len(health_payload["openrouter"]["credentials"]) == 4
    assert health_payload["openrouter"]["credentials"][1]["weight"] == 9
    assert "sk-or-key-" not in json.dumps(health_payload)

    auth_probe_command(SimpleNamespace(provider="openrouter", target=None))
    probe_out = capsys.readouterr().out
    assert "[OK]" in probe_out
    assert "sk-or-key-" not in probe_out

    # Exhausting an entry turns probe into non-zero exit with WARN for that entry.
    target_id = pool.entries()[0].id
    for _ in range(3):
        load_pool("openrouter").record_failure(target_id, persist=True)
    with pytest.raises(SystemExit) as exc:
        auth_probe_command(SimpleNamespace(provider="openrouter", target="1"))
    assert exc.value.code == 1


def test_auth_add_validates_before_save_and_protects_duplicate_batch_order(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    for key in ("OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "hermes").mkdir(parents=True, exist_ok=True)
    (tmp_path / "hermes" / "auth.json").write_text(json.dumps({"version": 1, "providers": {}}), encoding="utf-8")

    from hermes_cli.auth_commands import auth_add_command

    with pytest.raises(SystemExit):
        auth_add_command(
            SimpleNamespace(
                provider="openrouter",
                auth_type="api-key",
                api_key="sk-should-not-persist",
                api_keys=None,
                label="bad",
                weight=999,
                priority=None,
            )
        )
    assert load_pool("openrouter").entries() == []

    auth_add_command(
        SimpleNamespace(
            provider="openrouter",
            auth_type="api-key",
            api_key=None,
            api_keys="sk-first, sk-second",
            label="k",
            weight=2,
            priority=None,
        )
    )
    before_ids = [e.id for e in load_pool("openrouter").entries()]

    # Re-importing only duplicates with --priority 0 must NOT reorder the pool.
    auth_add_command(
        SimpleNamespace(
            provider="openrouter",
            auth_type="api-key",
            api_key=None,
            api_keys="sk-first",
            label="k",
            weight=2,
            priority=0,
        )
    )
    assert [e.id for e in load_pool("openrouter").entries()] == before_ids

    with pytest.raises(SystemExit):
        auth_add_command(
            SimpleNamespace(
                provider="openrouter",
                auth_type="api-key",
                api_key="sk-one",
                api_keys="sk-two",
                label="dup",
                weight=None,
                priority=None,
            )
        )

    with pytest.raises(SystemExit):
        auth_add_command(
            SimpleNamespace(
                provider="openrouter",
                auth_type="oauth",
                api_key=None,
                api_keys="sk-two",
                label="dup",
                weight=None,
                priority=None,
            )
        )


def test_auth_add_quota_group_limits_clear_and_health_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    for key in ("OPENROUTER_API_KEY", "OPENROUTER_API_KEYS"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "hermes").mkdir(parents=True, exist_ok=True)
    (tmp_path / "hermes" / "auth.json").write_text(json.dumps({"version": 1, "providers": {}}), encoding="utf-8")

    from hermes_cli.auth_commands import auth_add_command, auth_health_command, auth_limits_command

    auth_add_command(
        SimpleNamespace(
            provider="openrouter",
            auth_type="api-key",
            api_key="sk-group-1",
            api_keys=None,
            label="org1-key",
            weight=3,
            quota_group="org-alpha",
            priority=None,
        )
    )
    capsys.readouterr()

    # Invalid quota-group rejects cleanly before mutating stored limits.
    with pytest.raises(SystemExit):
        auth_limits_command(
            SimpleNamespace(
                provider="openrouter",
                target="1",
                quota_group="bad group with spaces",
                rpm=None,
                tpm=None,
                daily_budget=None,
                clear=False,
            )
        )
    assert load_pool("openrouter").entries()[0].extra.get("quota_group") == "org-alpha"

    auth_limits_command(
        SimpleNamespace(
            provider="openrouter",
            target="1",
            quota_group="org-beta",
            rpm=12,
            tpm=50000,
            daily_budget=5.5,
            clear=False,
        )
    )
    capsys.readouterr()

    auth_health_command(SimpleNamespace(provider="openrouter", json=True))
    payload = json.loads(capsys.readouterr().out)
    cred = payload["openrouter"]["credentials"][0]
    assert cred["quota_group"] == "org-beta"
    assert cred["rpm_limit"] == 12
    assert cred["tpm_limit"] == 50000
    assert cred["daily_budget_usd"] == pytest.approx(5.5)

    auth_limits_command(
        SimpleNamespace(
            provider="openrouter",
            target="1",
            quota_group=None,
            rpm=None,
            tpm=None,
            daily_budget=None,
            clear=True,
        )
    )
    cleared_extra = load_pool("openrouter").entries()[0].extra
    for key in ("quota_group", "rpm_limit", "tpm_limit", "daily_budget_usd"):
        assert key not in cleared_extra
