"""Shared web/CLI preference authority on an isolated local pool."""

import argparse
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli.auth_commands import auth_command
from hermes_cli.subcommands.auth import build_auth_parser
from hermes_cli.web_routers import oauth, ops
from hermes_cli import web_server


@pytest.fixture
def local_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    rows = [{"id": name, "label": name, "source": "manual", "auth_type": "api_key",
             "access_token": f"private-{name}", "priority": index}
            for index, name in enumerate(("first", "second"))]
    (tmp_path / "auth.json").write_text(json.dumps({"credential_pool": {"openai": rows}}))
    app = FastAPI()
    app.include_router(oauth.router)
    app.include_router(ops.router)
    monkeypatch.setattr(web_server, "_SESSION_TOKEN", "isolated-test-token")
    return TestClient(app)


def _cli(capsys, *words):
    parser = argparse.ArgumentParser()
    build_auth_parser(parser.add_subparsers(), cmd_auth=auth_command)
    args = parser.parse_args(["auth", "accounts", *words])
    args.func(args)
    return json.loads(capsys.readouterr().out)


def test_cli_and_dashboard_agree_on_switch_conflict_and_undo(local_accounts, capsys):
    client = local_accounts
    path = "/api/providers/accounts"
    assert client.post(path, json={"action": "list"}).status_code == 401
    client.headers["authorization"] = "Bearer isolated-test-token"
    inventory = client.post(path, json={"action": "list"})
    assert inventory.status_code == 200
    assert "private-" not in inventory.text
    rows = inventory.json()["accounts"]
    assert rows == _cli(capsys, "list")["accounts"]
    target = rows[1]["id"]
    payload = {"action": "switch", "provider": "openai", "account_id": target}
    assert client.post(path, json=payload).status_code == 400
    assert _cli(capsys, "switch", "openai", target, "--expected", "none")["verified"]
    assert client.post(path, json={**payload, "expected_id": None}).status_code == 409
    cleared = _cli(capsys, "clear", "openai", "--expected", target)
    assert cleared["verified"] and cleared["id"] is None
    after_clear = _cli(capsys, "list")
    assert after_clear["history"][0]["action"] == "clear"
    assert [row["id"] for row in after_clear["accounts"] if row["can_undo"]] == [target]
    restored = client.post(path, json={"action": "undo", "provider": "openai", "expected_id": None})
    assert restored.json()["id"] == target
    assert _cli(capsys, "clear", "openai", "--expected", target)["verified"]
    assert _cli(capsys, "switch", "openai", target, "--expected", "none")["verified"]
    assert client.post(path, json={"action": "undo", "provider": "openai", "expected_id": target}).json()["verified"]
    assert not any(row["preferred"] for row in _cli(capsys)["accounts"])


def test_account_load_balancing_settings(local_accounts):
    client = local_accounts
    path = "/api/providers/accounts"
    client.headers["authorization"] = "Bearer isolated-test-token"
    row = client.post(path, json={"action": "list"}).json()["accounts"][0]
    payload = dict(action="limits", provider=row["provider"], account_id=row["id"], weight=3, rpm_limit=10)
    response = client.post(path, json=payload)
    assert response.status_code == 200
    updated = next(item for item in response.json()["accounts"] if item["id"] == row["id"])
    assert updated["weight"] == 3 and updated["rpm_limit"] == 10
    assert client.post(path, json={**payload, "weight": 101}).status_code == 422
    assert client.post(path, json={**payload, "account_id": "0" * 32}).status_code == 409


def test_stale_routing_editor_cannot_replace_another_selection(local_accounts):
    client = local_accounts
    client.headers["authorization"] = "Bearer isolated-test-token"
    path = "/api/providers/accounts"
    first, second = client.post(path, json={"action": "list"}).json()["accounts"]
    edit = dict(action="routing", provider="openai", role="planner", expected_policy=None)
    saved = client.post(path, json={**edit, "ids": [first["id"]]})
    assert saved.status_code == 200
    assert client.post(path, json={**edit, "ids": [second["id"]]}).status_code == 409
    policy = saved.json()["routing"]["openai"]["planner"]
    assert policy["ids"] == [first["id"]]
    reset = client.post(path, json={**edit, "expected_policy": policy})
    assert "planner" not in reset.json()["routing"]["openai"]


def test_add_key_retry_and_remove_by_identity(local_accounts):
    client = local_accounts
    path = "/api/providers/accounts"
    client.headers["authorization"] = "Bearer isolated-test-token"
    payload = {"provider": "openai", "api_key": "private-third", "label": "third"}
    for _ in range(2):
        response = client.post("/api/credentials/pool", json=payload)
        assert response.status_code == 200 and "private-third" not in response.text
    rows = client.post(path, json={"action": "list"}).json()["accounts"]
    added = [row for row in rows if row["label"] == "third"]
    assert len(added) == 1 and added[0]["removable_key"]
    remove = dict(action="remove_key", provider="openai", account_id=added[0]["id"])
    remaining = client.post(path, json=remove).json()["accounts"]
    assert {row["id"] for row in remaining} == {row["id"] for row in rows} - {added[0]["id"]}
    assert client.post(path, json=remove).status_code == 409


@pytest.mark.parametrize("directory", ["", "account-secondary"])
def test_cli_login_is_never_an_additional_key(local_accounts, tmp_path, directory):
    provider = "antigravity-acp"
    row = dict(id="google", label="Google", source="manual", auth_type="api_key",
               access_token="agy-local-test", priority=0, login_dir=directory)
    (tmp_path / "auth.json").write_text(json.dumps({"credential_pool": {provider: [row]}}))
    local_accounts.headers["authorization"] = "Bearer isolated-test-token"
    path = "/api/providers/accounts"
    accounts = local_accounts.post(path, json={"action": "list"}).json()["accounts"]
    google = next(item for item in accounts if item["provider"] == provider)
    assert not google["removable_key"]
    remove = dict(action="remove_key", provider=provider, account_id=google["id"])
    assert local_accounts.post(path, json=remove).status_code == 400
