"""Profile-scoped preference selection, history and stale-write safety."""

import base64
import json

import pytest

from agent.account_health.identity import account_id
from agent.account_routing import preferred_id, switch, undo
from agent.credential_pool import CredentialPool, PooledCredential


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    return _seed_accounts(tmp_path, monkeypatch, ("first", "second", "dead"))


def _seed_accounts(tmp_path, monkeypatch, names):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    rows = [
        dict(id=name, label=name, source="manual", auth_type="api_key", priority=i, access_token=f"private-{name}")
        for i, name in enumerate(names)
    ]
    if "dead" in names:
        rows[names.index("dead")]["last_status"] = "dead"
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


def test_role_selection_isolated_and_inherits_provider_rotation(accounts, tmp_path):
    from agent.account_routing.roles import routing_role
    from agent.credential_pool import load_pool
    from hermes_cli.web_routers.oauth import AccountOperation, _account_inventory

    def save(**fields):
        return _account_inventory(AccountOperation(action="routing", provider="openai", **fields))

    result = save(strategy="round_robin")
    assert "least_inflight" in result["strategies"]
    save(role="planner", ids=[accounts[1]])
    save(role="executor", ids=[accounts[0]])
    with routing_role("planner"):
        planner = load_pool("openai")
    with routing_role("executor"):
        executor = load_pool("openai")
    assert planner.select().id == "second"
    assert executor.select().id == "first"
    assert planner.acquire_lease("first") is None
    assert planner._rotate_to(frozenset({"second"})) is None
    save(role="planner")
    with routing_role("planner"):
        pool = load_pool("openai")
        assert pool.select().id != pool.select().id


def test_add_workspace_keeps_original_and_updates_repeat_login(tmp_path, monkeypatch):
    from hermes_cli.auth_codex import _save_codex_tokens

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    def grant(workspace, refresh):
        claim = {"chatgpt_account_id": workspace, "chatgpt_user_id": "member"}
        payload = base64.urlsafe_b64encode(json.dumps({"https://api.openai.com/auth": claim}).encode()).decode()
        return {"access_token": f"header.{payload}.signature", "refresh_token": refresh}

    for workspace, token in [("personal", "one"), ("business", "two"), ("business", "three")]:
        _save_codex_tokens(grant(workspace, token), set_active=False, add_workspace=True)
    store = json.loads((tmp_path / "auth.json").read_text())
    assert store["providers"]["openai-codex"]["tokens"]["refresh_token"] == "one"
    assert [row["refresh_token"] for row in store["credential_pool"]["openai-codex"]] == ["three"]


def test_planner_rotation_does_not_reuse_the_executor_client(tmp_path, monkeypatch):
    from agent import auxiliary_client as aux
    from agent.account_routing.roles import routing_role
    from hermes_cli.web_routers.oauth import AccountOperation, _account_inventory

    accounts = _seed_accounts(tmp_path, monkeypatch, ("first", "second", "third", "executor"))
    _account_inventory(AccountOperation(action="routing", provider="openai", role="planner",
                                        ids=accounts[:3], strategy="round_robin"))
    monkeypatch.setattr(aux, "_client_cache", {})
    monkeypatch.setattr(aux, "resolve_provider_client", lambda *args, **kw: (kw["explicit_api_key"], "model"))
    with routing_role("planner"):
        picked = [aux._get_cached_client("openai", "model")[0] for _ in range(4)]
    assert picked == ["private-first", "private-second", "private-third", "private-first"]


def test_removed_planner_login_never_falls_through_to_singleton(monkeypatch):
    from agent import auxiliary_client as aux

    monkeypatch.setattr(aux, "role_policy", lambda provider: {"ids": ["removed"]})
    monkeypatch.setattr(aux, "_select_pool_entry", lambda *args: (False, None))
    monkeypatch.setattr(aux, "_read_codex_singleton_token", lambda: pytest.fail("used singleton"))
    assert aux._resolve_codex_credential_and_base()[0] is None
    monkeypatch.setitem(aux._CREDENTIAL_REFRESHERS, "openai-codex", lambda: pytest.fail("refreshed singleton"))
    assert not aux._refresh_provider_credentials("openai-codex")
