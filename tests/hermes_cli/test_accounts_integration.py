"""Shared web/CLI preference authority on an isolated local pool."""

import argparse
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli.auth_commands import auth_command
from hermes_cli.subcommands.auth import build_auth_parser
from hermes_cli.web_routers import oauth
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
