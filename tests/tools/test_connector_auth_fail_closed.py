"""Regression tests for fail-closed connector config and dispatch-time revalidation."""

from __future__ import annotations

import json

import pytest

import hermes_scope

from hermes_cli import config as config_mod
from hermes_cli.config_read_errors import FailedConfigRead
from tools.connectors.gateway import client as gw_client
from tools.connectors.gateway import files as gw_files
from tools.connectors.gateway.client import ConnectorClient
from tools.connectors.gateway.config import connector_allowed, load_config, set_connector_allowed
from tools.connectors.gateway.merge import partition_calls


class _Response:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body)
        self.headers: dict[str, str] = {}

    def json(self):
        return self._body


class _RecordingTransport:
    def __init__(self, *responses: _Response):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, *, headers=None, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "json": json})
        if self.responses:
            return self.responses.pop(0)
        return _Response(200, {"result": {"successful": True, "data": {"ok": True}}})


def _client(transport: _RecordingTransport) -> ConnectorClient:
    return ConnectorClient(
        transport=transport,
        endpoint_resolver=lambda: "https://tool-gateway.test",
        header_provider=lambda _url: {"Authorization": "Bearer test"},
        sleep=lambda _s: None,
    )


def test_unreadable_config_fails_closed_without_transport_or_receipt(tmp_path, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("tools:\n  connectors: [broken\n", encoding="utf-8")
    transport = _RecordingTransport()
    plans = list(partition_calls([{"name": "connectors__gmail__SEND_EMAIL", "arguments": {}}]).remote)

    with hermes_scope.push_state(home=str(home)):
        config_mod._LOAD_CONFIG_CACHE.clear()
        cfg = load_config()
        assert cfg.config_unreadable is True
        assert cfg.enabled is False
        assert connector_allowed("gmail") is False

        exec_results = gw_files.execute_with_files(_client(transport), plans, "task-unreadable")
        assert exec_results[0]["error"]["code"] == "CONNECTOR_CONFIG_UNREADABLE"
        assert transport.calls == []
        assert not (home / "connector-receipts").exists()


def test_config_exception_does_not_disclose_profile_text(monkeypatch):
    def unreadable():
        raise ValueError("private YAML content")

    monkeypatch.setattr(config_mod, "load_config_readonly", unreadable)
    denial = gw_client.connector_denial("gmail")
    assert denial["code"] == "CONNECTOR_CONFIG_UNREADABLE"
    assert "private YAML content" not in str(denial)


def test_failed_config_read_fails_closed(monkeypatch):
    monkeypatch.setattr(
        config_mod,
        "load_config_readonly",
        lambda: FailedConfigRead({}, error=PermissionError("denied"), fallback="defaults"),
    )
    cfg = load_config()
    assert cfg.config_unreadable is True
    assert connector_allowed("gmail") is False


def test_connector_disabled_during_prepare_blocks_dispatch(tmp_path, monkeypatch):
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("tools:\n  connectors:\n    enabled: true\n", encoding="utf-8")
    transport = _RecordingTransport()
    plans = list(partition_calls([{"name": "connectors__gmail__SEND_EMAIL", "arguments": {}}]).remote)
    real_prepare = gw_files.prepare

    def revoking_prepare(client, plan, task, stack):
        prepared = real_prepare(client, plan, task, stack)
        set_connector_allowed("gmail", False)
        config_mod._LOAD_CONFIG_CACHE.clear()
        return prepared

    monkeypatch.setattr(gw_files, "prepare", revoking_prepare)

    with hermes_scope.push_state(home=str(home)):
        config_mod._LOAD_CONFIG_CACHE.clear()
        results = gw_files.execute_with_files(_client(transport), plans, "task-revoke-mid-prep")
        assert results[0]["error"]["code"] == "CONNECTOR_OFF_FOR_AGENT"
        assert transport.calls == []
        assert not (home / "connector-receipts").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_connector_disabled_before_retry_blocks_retry_dispatch(tmp_path, monkeypatch, legacy):
    origins = {"https://tool-gateway.test"} if legacy else set()
    monkeypatch.setattr(gw_client, "_LEGACY_EXECUTE_ORIGINS", origins)
    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("tools:\n  connectors:\n    enabled: true\n", encoding="utf-8")
    plans = list(partition_calls([{"name": "connectors__gmail__SEND_EMAIL", "arguments": {}}]).remote)

    class _RevokingOnRetryTransport(_RecordingTransport):
        def request(self, method, url, *, headers=None, json=None, timeout=None):
            self.calls.append({"method": method, "url": url, "json": json})
            set_connector_allowed("gmail", False)
            config_mod._LOAD_CONFIG_CACHE.clear()
            return _Response(503, {"code": "TEMP_UNAVAILABLE", "message": "retry"})

    transport = _RevokingOnRetryTransport()
    with hermes_scope.push_state(home=str(home)):
        config_mod._LOAD_CONFIG_CACHE.clear()
        results = _client(transport).execute(plans)
        assert len(transport.calls) == 1
        assert results[0]["error"]["code"] == "OUTCOME_UNKNOWN"


@pytest.mark.parametrize("section", ["null", "[gmail]", "{enabled: maybe}", "{disabled_connectors: 7}",
                                     "{disabled_connectors: [gmail, {}]}", "{enabled: null}"])
def test_invalid_policy_blocks_execution(tmp_path, section):
    with hermes_scope.push_state(home=str(tmp_path)):
        assert connector_allowed("gmail")
        (tmp_path / "config.yaml").write_text(f"tools:\n  connectors: {section}\n", encoding="utf-8")
        assert not connector_allowed("gmail")


def test_revocation_during_header_refresh_stops_transport(tmp_path):
    transport = _RecordingTransport()
    plans = partition_calls([{"name": "connectors__gmail__SEND_EMAIL", "arguments": {}}]).remote

    def refresh(url):
        set_connector_allowed("gmail", False)
        return {"Authorization": "Bearer test"}

    with hermes_scope.push_state(home=str(tmp_path)):
        client = ConnectorClient(transport=transport, endpoint_resolver=lambda: "https://tool-gateway.test",
                                 header_provider=refresh)
        result, = client.execute(plans)
        assert not transport.calls
        assert result["error"]["code"] == "CONNECTOR_OFF_FOR_AGENT"
