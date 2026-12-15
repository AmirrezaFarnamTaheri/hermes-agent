"""Only exact, authorized provider evidence can corroborate a pending public merge."""
import json

import pytest

from tools.connectors.gateway import receipts
from tools.connectors.gateway.merge import partition_calls
from tools.managed_gateway_identity import CallRef


def _plan(**overrides):
    args = {"owner": "example", "repo": "demo", "pull_number": 12, "sha": "1" * 40}
    args.update(overrides)
    return partition_calls([{"name": "connectors__github__MERGE_PULL_REQUEST", "arguments": args}]).remote[0]


def _merge(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    reservation = receipts.reserve(CallRef(turn_id="t", tool_call_id="merge"), [_plan()])
    receipts.mark_dispatch(reservation, [0])
    return receipts.pending("github")[0]["id"]


def test_exact_match_requires_fresh_authorization_and_preserves_guard(tmp_path, monkeypatch):
    from tools.connectors.gateway import reconciliation as checks
    from tools.connectors.gateway import config

    key = _merge(tmp_path, monkeypatch)
    requests = []

    def provider(path):
        requests.append(path)
        return {"merged": True, "number": 12, "head": {"sha": "1" * 40},
                "base": {"repo": {"full_name": "example/demo"}}, "merge_commit_sha": "2" * 40}

    monkeypatch.setattr(checks, "_github_read", provider)
    assert checks.check_public(key, _plan(repo="other"))["status"] == "unresolved"
    with monkeypatch.context() as m:
        m.setattr(config, "load_config", lambda: config.ConnectorConfig(enabled=False))
        assert checks.check_public(key, _plan())["reason"] == "CONNECTORS_DISABLED"
    assert requests == []
    evidence = checks.check_public(key, _plan())
    assert evidence == {"status": "effect_observed", "merge_commit_sha": "2" * 40}
    assert requests == ["/repos/example/demo/pulls/12"]
    assert receipts.pending("github")[0]["id"] == key


@pytest.mark.parametrize("response", [None, {}, {"merged": False},
                                      {"merged": True, "number": 12, "head": {"sha": "3" * 40}}])
def test_missing_or_divergent_evidence_never_releases(tmp_path, monkeypatch, response):
    from tools.connectors.gateway import reconciliation as checks

    key = _merge(tmp_path, monkeypatch)
    monkeypatch.setattr(checks, "_github_read", lambda path: response)
    assert checks.check_public(key, _plan())["status"] == "unresolved"
    assert receipts.pending("github")[0]["id"] == key


def test_saved_evidence_is_offline_and_distinct_from_live_confirmation(tmp_path, monkeypatch):
    from tools.connectors.gateway import reconciliation as checks

    key = _merge(tmp_path, monkeypatch)
    monkeypatch.setattr(checks, "_github_read", lambda path: pytest.fail("unexpected network"))
    response = tmp_path / "provider.json"
    data = {"merged": True, "number": 12, "head": {"sha": "1" * 40},
            "base": {"repo": {"full_name": "example/demo"}}, "merge_commit_sha": "2" * 40}
    response.write_text(json.dumps(data))
    assert checks.check_public(key, _plan(), saved_response=response)["status"] == "saved_evidence_matches"
    data["head"]["sha"] = "4" * 40
    response.write_text(json.dumps(data))
    assert checks.check_public(key, _plan(), saved_response=response)["status"] == "unresolved"
    assert receipts.pending("github")[0]["id"] == key
