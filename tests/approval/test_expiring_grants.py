"""Regression tests for expiring (TTL) session approval grants."""

import pytest

from approval import gate as approval
from hermes_constants import reset_hermes_home_override, set_hermes_home_override


@pytest.fixture(autouse=True)
def _clean_session():
    approval.clear_session("ttl-sess")
    yield
    approval.clear_session("ttl-sess")


def test_ttl_grant_expires_and_can_be_promoted_to_untimed(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(approval.time, "monotonic", lambda: clock[0])

    approval.approve_session("ttl-sess", "git push", ttl_seconds=15.0)
    assert approval.is_approved("ttl-sess", "git push") is True

    clock[0] = 114.9
    assert approval.is_approved("ttl-sess", "git push") is True

    clock[0] = 115.0
    assert approval.is_approved("ttl-sess", "git push") is False

    # Re-grant with TTL, then clear expiry via untimed approve_session.
    approval.approve_session("ttl-sess", "git push", ttl_seconds=5.0)
    approval.approve_session("ttl-sess", "git push")
    clock[0] = 1000.0
    assert approval.is_approved("ttl-sess", "git push") is True


def test_ttl_grants_are_isolated_per_profile_and_cleaned_on_clear(tmp_path, monkeypatch):
    clock = [200.0]
    monkeypatch.setattr(approval.time, "monotonic", lambda: clock[0])

    prof_a = tmp_path / "prof_a"
    prof_b = tmp_path / "prof_b"
    prof_a.mkdir()
    prof_b.mkdir()

    tok_a = set_hermes_home_override(prof_a)
    try:
        approval.approve_session("ttl-sess", "docker ps", ttl_seconds=10.0)
        assert approval.is_approved("ttl-sess", "docker ps") is True
    finally:
        reset_hermes_home_override(tok_a)

    tok_b = set_hermes_home_override(prof_b)
    try:
        assert approval.is_approved("ttl-sess", "docker ps") is False
    finally:
        reset_hermes_home_override(tok_b)

    clock[0] = 211.0
    assert approval.revoke_expired_session_grants("ttl-sess") == 1
    assert approval.revoke_expired_session_grants("ttl-sess") == 0

    tok_a = set_hermes_home_override(prof_a)
    try:
        approval.approve_session("ttl-sess", "npm test", ttl_seconds=60.0)
        approval.clear_session("ttl-sess")
        assert approval.is_approved("ttl-sess", "npm test") is False
    finally:
        reset_hermes_home_override(tok_a)


@pytest.mark.parametrize("bad_ttl", [0, -5, True, False, float("nan"), float("inf"), "10"])
def test_invalid_ttl_raises(bad_ttl):
    with pytest.raises(ValueError, match="ttl_seconds"):
        approval.approve_session("ttl-sess", "git status", ttl_seconds=bad_ttl)


def test_inspection_and_revocation_only_reduce_session_authority(monkeypatch):
    from hermes_cli.approval_mode import session_approval_command

    monkeypatch.setattr(approval.time, "monotonic", lambda: 100.0)
    approval.approve_session("ttl-sess", "deploy project", ttl_seconds=15)
    assert session_approval_command("other", "grants") == "{}"
    session_approval_command("ttl-sess", "expire 60 deploy project")
    assert approval.session_grants("ttl-sess") == {"deploy project": 15}
    session_approval_command("ttl-sess", "expire 3 deploy project")
    assert approval.session_grants("ttl-sess") == {"deploy project": 3}
    session_approval_command("other", "revoke deploy project")
    assert approval.is_approved("ttl-sess", "deploy project")
    session_approval_command("ttl-sess", "revoke deploy project")
    assert not approval.is_approved("ttl-sess", "deploy project")
    assert not approval.restrict_session_grant("ttl-sess", "deploy project", 5)
