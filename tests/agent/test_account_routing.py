"""Profile-scoped preference selection, history and stale-write safety."""

import base64
import json

import pytest

from agent.account_health.identity import account_id
from agent.account_routing import preferred_id, switch, undo
from agent.credential_pool import CredentialPool, PooledCredential


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    rows = [
        dict(id=name, label=name, source="manual", auth_type="api_key", priority=i, access_token=f"private-{name}")
        for i, name in enumerate(("first", "second", "dead"))
    ]
    rows[2]["last_status"] = "dead"
    (tmp_path / "auth.json").write_text(json.dumps({"credential_pool": {"openai": rows}}))
    return [account_id(PooledCredential.from_dict("openai", row)) for row in rows]


def test_preference_and_undo_change_new_selections_only(accounts, tmp_path):
    a, b, _ = accounts
    rows = json.loads((tmp_path / "auth.json").read_text())["credential_pool"]["openai"]
    pool = CredentialPool("openai", [PooledCredential.from_dict("openai", row) for row in rows])
    assert pool.acquire_lease() == "first"
    result = switch("openai", b, expected_id=None)
    assert result["verified"] and preferred_id("openai") == b
    assert pool.current().id == "first"
    assert pool.choose().id == "second"
    assert pool.acquire_lease() == "second"
    switch("openai", a, expected_id=b)
    assert undo("openai", expected_id=a)["id"] == b
    with pytest.raises(ValueError):
        undo("openai", expected_id=b)
    assert "private-" not in next((tmp_path / "account-routing").glob("*.json")).read_text()


def test_stale_writes_and_ineligible_targets_leave_route_untouched(accounts, monkeypatch, tmp_path):
    a, b, dead = accounts
    switch("openai", a, expected_id=None)
    with pytest.raises(ValueError):
        switch("openai", b, expected_id=None)
    with pytest.raises(ValueError):
        undo("openai", expected_id=b)
    for invalid in [dead, "unknown"]:
        with pytest.raises(ValueError):
            switch("openai", invalid, expected_id=a)
    assert preferred_id("openai") == a
    assert undo("openai", expected_id=a)["id"] is None
    switch("openai", b, expected_id=None)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "other"))
    assert preferred_id("openai") is None


def test_changed_codex_identity_does_not_inherit_a_preference(tmp_path, monkeypatch):
    from agent.account_routing.preferences import preferred_entry

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    provider = "openai-codex"

    def row(subject):
        claims = {"sub": subject, "https://api.openai.com/auth": {"chatgpt_account_id": "workspace"}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return dict(id="slot", label="slot", auth_type="oauth", priority=0, source="manual",
                    access_token=f"header.{payload}.signature")

    (tmp_path / "auth.json").write_text(json.dumps({"credential_pool": {provider: [row("owner")]}}))
    switch(provider, account_id(PooledCredential.from_dict(provider, row("owner"))), expected_id=None)
    assert preferred_entry(provider, [PooledCredential.from_dict(provider, row("other"))]) is None


def test_removal_during_verification_restores_last_preference(accounts, monkeypatch):
    from agent.account_routing import preferences

    a, b, _ = accounts
    switch("openai", a, expected_id=None)
    candidates = iter((preferences._eligible("openai"), []))
    monkeypatch.setattr(preferences, "_eligible", lambda _: next(candidates))
    with pytest.raises(ValueError, match="confirm"):
        switch("openai", b, expected_id=a)
    assert preferred_id("openai") == a


def test_replaced_opaque_key_cannot_inherit_preference(accounts, tmp_path):
    from agent.account_routing.preferences import preferred_entry

    switch("openai", accounts[0], expected_id=None)
    row = json.loads((tmp_path / "auth.json").read_text())["credential_pool"]["openai"][0]
    row["access_token"] = "replacement"
    assert preferred_entry("openai", [PooledCredential.from_dict("openai", row)]) is None


def test_replacement_between_listing_and_confirmation_is_rejected(accounts, tmp_path):
    path = tmp_path / "auth.json"
    store = json.loads(path.read_text())
    store["credential_pool"]["openai"][0]["access_token"] = "new-owner"
    path.write_text(json.dumps(store))
    with pytest.raises(ValueError, match="missing or unavailable"):
        switch("openai", accounts[0], expected_id=None)
    assert preferred_id("openai") is None
