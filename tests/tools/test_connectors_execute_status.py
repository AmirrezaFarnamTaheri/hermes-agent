"""Single-call execute: every failure status becomes the call's own error entry, the model-facing
shape stays what the array envelope produced, and an older gateway still works through the array form.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
import time

import pytest

from tools.connectors.gateway import client as client_module
from tools.connectors.gateway.client import ConnectorClient
from tools.connectors.gateway.errors import GatewayAuthError
from tools.connectors.gateway.merge import partition_calls, splice_remote_results
from tools.connectors.gateway.wire import EXECUTE_ERROR_CODES
from tools.connectors.turn import CARD, LINK, SIDE, scoped_connection_surface


class FakeResponse:
    def __init__(self, status_code, body, headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def request(self, method, url, *, headers=None, json=None, timeout=None):
        self.requests.append({"url": url, "headers": dict(headers or {}), "json": json})
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


@pytest.fixture(autouse=True)
def _fresh_legacy_memory(monkeypatch):
    monkeypatch.setattr(client_module, "_LEGACY_EXECUTE_ORIGINS", set())


def make_client(transport, sleeps=None):
    return ConnectorClient(
        transport=transport,
        endpoint_resolver=lambda: "https://tool-gateway.test",
        header_provider=lambda url: {"Authorization": "Bearer t"},
        sleep=(sleeps.append if sleeps is not None else lambda s: None),
    )


CALL = [{"name": "connectors__gmail__SEND_EMAIL", "arguments": {"to": "x"}}]


def planned(calls=CALL):
    return partition_calls(calls).remote


def failure(code, status, **extra):
    family = EXECUTE_ERROR_CODES[code][0]
    body = {"code": code, "family": family, "message": f"{code} message", "connector": "gmail",
            "requestId": "req_9", **extra}
    return FakeResponse(status, body)


def model_entry(transport, surface=LINK):
    plans = planned()
    with scoped_connection_surface(surface):
        return splice_remote_results(plans, make_client(transport).execute(plans))[0]


# Codes whose status is retried once: the second answer is the one the model sees.
RETRIED = {502, 503, 504}


@pytest.mark.parametrize("code", sorted(EXECUTE_ERROR_CODES))
def test_every_code_is_the_calls_error_entry_with_code_message_and_family(code):
    family, status = EXECUTE_ERROR_CODES[code]
    answers = [failure(code, status, hint="check the input")]
    if status in RETRIED:
        answers.append(failure(code, status, hint="check the input"))
    transport = FakeTransport(*answers)

    raw = make_client(transport).execute(planned())[0]
    entry = model_entry(FakeTransport(*answers))

    assert raw["data"] is None
    assert raw["error"]["status"] == status and raw["error"]["request_id"] == "req_9"
    error = entry["error"]
    assert error["code"] == code
    assert error["family"] == family
    assert error["connector"] == "gmail"
    # Transport details stay in logs; they never reach the model.
    assert "status" not in error and "request_id" not in error
    if code not in ("CONNECTION_REQUIRED", "CONNECTION_EXPIRED"):
        assert error["message"] == f"{code} message"
        assert error["hint"] == "check the input"
    assert len(transport.requests) == (2 if status in RETRIED else 1)


def test_alias_and_invalid_argument_failures_keep_the_gateways_hint():
    for code in ("ALIAS_REQUIRED", "ALIAS_UNKNOWN", "INVALID_ARGUMENTS"):
        entry = model_entry(FakeTransport(failure(code, 422, hint="name one of: work, personal")))
        assert entry["error"]["hint"] == "name one of: work, personal"


def test_alias_failures_forward_account_choice_details_and_omit_when_absent():
    details = {"kind": "account_choice", "accounts": ["home", "work"]}
    for code in ("ALIAS_REQUIRED", "ALIAS_UNKNOWN"):
        entry = model_entry(FakeTransport(failure(code, 422, details=details)))
        assert entry["error"]["details"] == details

    absent = model_entry(FakeTransport(failure("ALIAS_UNKNOWN", 422)))
    assert "details" not in absent["error"]


def test_unknown_details_kind_from_newer_gateway_renders_without_details():
    body = {
        "code": "PROVIDER_ERROR",
        "family": "backend",
        "message": "future failure",
        "connector": "gmail",
        "details": {"kind": "future_kind", "extra": 123},
        "requestId": "req_4",
    }
    entry = model_entry(FakeTransport(FakeResponse(409, body)))
    assert entry["error"] == {
        "code": "PROVIDER_ERROR",
        "message": "future failure",
        "connector": "gmail",
        "family": "backend",
    }


def test_artifact_refusals_show_the_model_their_limit_and_retryability_but_not_pre_commit():
    quota = {"code": "QUOTA_EXCEEDED", "family": "product", "message": "Quota reached.", "requestId": "req_5",
             "details": {"kind": "artifact", "limit": "artifacts.max-artifacts", "retryable": False, "pre_commit": True}}
    stale = {**quota, "code": "STALE_BASE", "details": {"kind": "artifact", "head_version": 4, "retryable": False,
                                                        "agent_fixable": True}}
    misplaced = {**quota, "code": "STALE_BASE"}

    entries = [model_entry(FakeTransport(FakeResponse(409, body)))["error"] for body in (quota, stale, misplaced)]

    assert [entry.get("details") for entry in entries] == [
        {"kind": "artifact", "limit": "artifacts.max-artifacts", "retryable": False},
        {"kind": "artifact", "head_version": 4, "retryable": False, "agent_fixable": True},
        None,
    ]


def test_an_unknown_code_with_a_family_still_renders():
    body = {"code": "SOMETHING_NEW", "family": "backend", "message": "new failure"}
    entry = model_entry(FakeTransport(FakeResponse(500, body)))
    assert entry["error"] == {"code": "SOMETHING_NEW", "message": "new failure", "family": "backend"}


def test_a_failed_call_logs_its_code_and_the_gateways_request_id(caplog):
    caplog.set_level(logging.DEBUG)
    make_client(FakeTransport(failure("TOOL_NOT_ALLOWED", 403))).execute(planned())
    lines = [r for r in caplog.records if r.getMessage().startswith("connector connectors.execute")]
    assert [(r.levelno, r.getMessage()) for r in lines] == [
        (logging.WARNING, "connector connectors.execute 403 TOOL_NOT_ALLOWED request_id=req_9 dispatch=-")]


def test_success_returns_the_result_data():
    body = {"result": {"connector": "gmail", "tool": "GMAIL_SEND_EMAIL", "data": {"id": "m1"}, "account": "work"}}
    entry = model_entry(FakeTransport(FakeResponse(200, body)))
    assert entry == {"index": 0, "name": "connectors__gmail__SEND_EMAIL", "response": {"id": "m1"}, "account": "work"}


# ---------------------------------------------------------------------------
# connection codes keep the card / link behaviour
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("code", ["CONNECTION_REQUIRED", "CONNECTION_EXPIRED"])
def test_connection_codes_show_a_card_where_one_exists_and_a_link_elsewhere(code):
    link_body = dict(connector="gmail", connectUrl="https://example.test/c/1", connectionId="ca_1")

    card = model_entry(FakeTransport(failure(code, 409, **link_body)), CARD)["error"]
    assert card["code"] == code and card["connect_card_available"] is True
    assert "connect_url" not in card and "manage_connections" in card["hint"]

    side = model_entry(FakeTransport(failure(code, 409, **link_body)), SIDE)["error"]
    assert "connect_url" not in side and "Only the main agent" in side["hint"]

    link = model_entry(FakeTransport(failure(code, 409, **link_body)), LINK)["error"]
    assert link["connect_url"] == "https://example.test/c/1"


def test_expired_wording_says_reconnect_and_required_wording_is_unchanged():
    expired = model_entry(FakeTransport(failure("CONNECTION_EXPIRED", 409)), CARD)["error"]
    assert "expired" in expired["hint"] and "reconnect" in expired["hint"]

    required = model_entry(FakeTransport(failure("CONNECTION_REQUIRED", 409)), CARD)["error"]
    assert required["hint"] == (
        "This app is not connected. Call manage_connections to open a connection card for it; "
        "there is no link to show the user.")


# ---------------------------------------------------------------------------
# retry policy
# ---------------------------------------------------------------------------


def _http_date(offset):
    from email.utils import formatdate

    return formatdate(time.time() + offset, usegmt=True)


# name -> (the 429's headers, the longest wait it may take); each is retried once, under the same key.
_SHORT_WAITS = {
    "seconds": ({"Retry-After": "2"}, 2.0),
    "lowercase-seconds": ({"retry-after": "2"}, 2.0),
    "the-limit": ({"Retry-After": "10"}, 10.0),
    "short-date": (lambda: {"Retry-After": _http_date(5)}, 10.0),
    "lowercase-short-date": (lambda: {"retry-after": _http_date(5)}, 10.0),
    "past-date": ({"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}, 0.0),
}


@pytest.mark.parametrize("wait", list(_SHORT_WAITS))
def test_429_with_a_short_retry_after_waits_and_retries_under_the_same_key(wait):
    """Seconds or an HTTP date, in either header casing (the shared ``Retry-After`` parser): a wait of
    at most 10 seconds is taken, and the one retry reuses the key and is guarded like the first send."""
    headers, longest = _SHORT_WAITS[wait]
    sleeps, guarded = [], []
    ok = FakeResponse(200, {"result": {"data": "sent"}})
    limited = FakeResponse(429, {"code": "PROVIDER_RATE_LIMITED", "family": "backend", "message": "slow"},
                           headers() if callable(headers) else headers)
    transport = FakeTransport(limited, ok)
    (result,) = make_client(transport, sleeps).execute(planned(), before_send=lambda: guarded.append(1))
    assert result == {"data": "sent", "error": None}
    assert len(transport.requests) == 2 and len(guarded) == 2
    assert all(0 < slept <= longest for slept in sleeps) and len(sleeps) == (1 if longest else 0)
    if wait.endswith("seconds") or wait == "the-limit":
        assert sleeps == [longest]
    keys = {r["headers"]["x-idempotency-key"] for r in transport.requests}
    assert len(keys) == 1


@pytest.mark.parametrize("headers", [
    {}, {"Retry-After": "120"}, {"retry-after": "120"}, {"Retry-After": "10.5"},
    {"Retry-After": "-1"}, {"retry-after": "-0.5"}, {"Retry-After": "soon"}, {"Retry-After": "nan"},
    {"Retry-After": "inf"}, {"Retry-After": "1e400"}, {"Retry-After": "Wed, 21 Oct 2099 07:28:00 GMT"},
], ids=["absent", "long", "lowercase-long", "just-over", "negative", "lowercase-negative", "invalid", "nan",
        "inf", "overflow", "long-date"])
def test_429_without_a_usable_retry_after_is_returned_not_retried(headers):
    limited = FakeResponse(429, {"code": "PROVIDER_RATE_LIMITED", "family": "backend", "message": "slow"}, headers)
    transport = FakeTransport(limited)
    (result,) = make_client(transport).execute(planned())
    assert result["error"]["code"] == "PROVIDER_RATE_LIMITED"
    assert len(transport.requests) == 1


def test_product_failures_are_never_retried():
    for code, (family, status) in EXECUTE_ERROR_CODES.items():
        if family != "product":
            continue
        transport = FakeTransport(failure(code, status))
        make_client(transport).execute(planned())
        assert len(transport.requests) == 1, code


def test_a_failure_status_without_a_call_error_body_is_still_a_route_failure():
    transport = FakeTransport(FakeResponse(401, {"error": {"code": "UNAUTHORIZED", "message": "expired"}}))
    with pytest.raises(GatewayAuthError):
        make_client(transport).execute(planned())


# ---------------------------------------------------------------------------
# older gateway: array form once, then remembered
# ---------------------------------------------------------------------------


OLD_GATEWAY_400 = FakeResponse(400, {
    "error": "Invalid request body",
    "issues": [{"code": "invalid_type", "path": ["tools"], "message": "Required"}],
})


def envelope(*results):
    return FakeResponse(200, {"results": list(results), "successCount": 0, "errorCount": 0, "totalCount": 0})


def test_an_older_gateway_gets_the_array_form_once_and_is_remembered():
    two = planned(CALL + [{"name": "connectors__slack__POST_MESSAGE", "arguments": {}}])
    transport = FakeTransport(
        OLD_GATEWAY_400,
        envelope({"data": "a"}, {"error": {"code": "TOOL_NOT_ALLOWED", "message": "blocked"}}),
        envelope({"data": "c"}),
    )
    client = make_client(transport)

    first = client.execute(two)
    assert [r["json"] for r in transport.requests[:2]] == [
        {"call": {"connector": "gmail", "tool": "SEND_EMAIL", "arguments": {"to": "x"}}},
        {"tools": [{"connector": "gmail", "tool": "SEND_EMAIL", "arguments": {"to": "x"}},
                   {"connector": "slack", "tool": "POST_MESSAGE", "arguments": {}}]},
    ]
    assert first[0] == {"data": "a", "error": None}
    assert first[1]["error"]["code"] == "TOOL_NOT_ALLOWED"

    # The next execute goes straight to the array form: no second rejected single call.
    second = client.execute(planned())
    assert "tools" in transport.requests[2]["json"] and len(transport.requests) == 3
    assert second == [{"data": "c", "error": None}]



def test_an_array_form_call_failure_logs_the_gateways_request_id(caplog):
    caplog.set_level(logging.DEBUG)
    blocked = envelope({"error": {"code": "TOOL_NOT_ALLOWED", "message": "blocked"}})
    blocked.headers = {"x-request-id": "arr_7"}
    make_client(FakeTransport(OLD_GATEWAY_400, blocked)).execute(planned())
    lines = [(r.levelno, r.getMessage()) for r in caplog.records if r.getMessage().startswith("connector connectors.execute 200")]
    assert lines == [(logging.WARNING, "connector connectors.execute 200 TOOL_NOT_ALLOWED request_id=arr_7 dispatch=-")]

def test_a_new_gateways_own_validation_error_is_not_mistaken_for_an_old_gateway():
    body = {"code": "VALIDATION_ERROR", "message": "call.arguments must be an object"}
    transport = FakeTransport(FakeResponse(400, body))
    with pytest.raises(Exception):
        make_client(transport).execute(planned())
    assert len(transport.requests) == 1
    assert client_module._LEGACY_EXECUTE_ORIGINS == set()


@pytest.mark.parametrize("first", [FakeResponse(502, {}), ConnectionError("response lost")])
def test_uncertain_execute_cannot_switch_to_fresh_legacy_key(first):
    from tools.connectors.gateway.errors import ToolGatewayError

    transport = FakeTransport(first, OLD_GATEWAY_400, envelope({"data": "duplicate"}))
    with pytest.raises(ToolGatewayError) as caught:
        make_client(transport).execute(planned())
    assert caught.value.code == "OUTCOME_UNKNOWN"
    assert not caught.value.retryable
    assert len(transport.requests) == 2
    assert len({r["headers"]["x-idempotency-key"] for r in transport.requests}) == 1
    assert client_module._LEGACY_EXECUTE_ORIGINS == set()


def test_interrupted_send_and_confirmed_send_cannot_replay(tmp_path, monkeypatch):
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    success = FakeResponse(200, {"result": {"connector": "gmail", "tool": "SEND_EMAIL", "data": {"id": "m1"}}})
    for key, response, code in (("lost", KeyboardInterrupt(), "OUTCOME_UNKNOWN"), ("sent", success, "ALREADY_SENT")):
        ref = CallRef(turn_id="turn", tool_call_id=key)
        client = make_client(FakeTransport(response))
        client._call = ref
        if key == "lost":
            with pytest.raises(KeyboardInterrupt):
                client.execute(planned())
        else:
            assert client.execute(planned())[0]["data"]["id"] == "m1"
        transport = FakeTransport(success)
        fresh = make_client(transport)
        fresh._call = ref
        with pytest.raises(ToolGatewayError) as error:
            fresh.execute(planned())
        assert error.value.code == code
        assert transport.requests == []


def test_partial_results_preserve_earlier_success():
    success = FakeResponse(200, {"result": {"connector": "gmail", "tool": "SEND_EMAIL", "data": {"id": "m1"}}})
    transport = FakeTransport(success, ConnectionError(), ConnectionError())
    results = make_client(transport).execute(planned(CALL * 3))
    assert results[0]["data"] == {"id": "m1"}
    assert [r["error"]["code"] for r in results[1:]] == ["OUTCOME_UNKNOWN", "NOT_DISPATCHED"]


def test_reconcile_requires_stale_unknown_and_replay_checks_arguments(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ref = CallRef(turn_id="turn", tool_call_id="first")
    path, ids, now = receipts.reserve(ref, planned())
    key = next(iter(ids.values()))
    with pytest.raises(ValueError):
        receipts.reconcile(key, "not-sent")
    with monkeypatch.context() as patch:
        patch.setattr(receipts.time, "time", lambda: now + 121)
        receipts.reconcile(key, "sent")
    for calls in (CALL * 2, [dict(CALL[0], arguments={"to": "different"})]):
        with pytest.raises(ToolGatewayError) as error:
            receipts.reserve(ref, planned(calls))
        assert error.value.code == "OUTCOME_UNKNOWN"
    assert "arguments" not in path.read_text()

@pytest.mark.parametrize("legacy", [False, True])
def test_no_token_releases_undispatched_reservations(tmp_path, monkeypatch, legacy):
    from tools.connectors.gateway import receipts
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    if legacy:
        client_module._LEGACY_EXECUTE_ORIGINS.add("https://tool-gateway.test")
    success = (envelope({"data": {"id": "m1"}}, {"data": {"id": "m2"}}) if legacy else
               FakeResponse(200, {"result": {"connector": "gmail", "tool": "SEND_EMAIL",
                                            "data": {"id": "m1"}}}))
    transport = FakeTransport(success, success)
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="no-token")
    client._header_provider = lambda url: {}
    with pytest.raises(GatewayAuthError) as error:
        client.execute(planned(CALL * 2))
    assert error.value.code == "NO_TOKEN"
    assert transport.requests == []
    assert receipts._read(receipts._path()) == {}
    client._header_provider = lambda url: {"Authorization": "Bearer t"}
    assert all(result["error"] is None for result in client.execute(planned(CALL * 2)))


def test_no_origin_releases_undispatched_reservations(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import GatewayUnavailable
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    transport = FakeTransport()
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="no-origin")
    client._endpoint_resolver = lambda: None
    with pytest.raises(GatewayUnavailable) as error:
        client.execute(planned(CALL * 2))
    assert error.value.code == "NO_ORIGIN"
    assert transport.requests == []
    assert receipts._read(receipts._path()) == {}


@pytest.mark.parametrize("legacy", [False, True])
def test_lost_token_after_transport_retains_attempted_receipts(tmp_path, monkeypatch, legacy):
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    if legacy:
        client_module._LEGACY_EXECUTE_ORIGINS.add("https://tool-gateway.test")
    transport = FakeTransport(ConnectionError("response lost"))
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="lost-token")
    headers = iter([{"Authorization": "Bearer t"}, {}])
    client._header_provider = lambda url: next(headers)
    with pytest.raises(ToolGatewayError) as error:
        client.execute(planned(CALL * 3))
    assert error.value.code == "OUTCOME_UNKNOWN"
    assert len(transport.requests) == 1
    records = receipts._read(receipts._path())
    positions = range(3) if legacy else range(1)
    assert set(records) == {receipts._digest(["turn", "lost-token", p]) for p in positions}
    assert all(record["state"] == "unknown" for record in records.values())


def test_mid_batch_no_token_preserves_success_and_releases_suffix(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    success = FakeResponse(200, {"result": {"connector": "gmail", "tool": "SEND_EMAIL",
                                         "data": {"id": "m1"}}})
    transport = FakeTransport(success)
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="partial")
    headers = iter([{"Authorization": "Bearer t"}, {}])
    client._header_provider = lambda url: next(headers)
    results = client.execute(planned(CALL * 3))
    assert results[0]["data"] == {"id": "m1"}
    assert [r["error"]["code"] for r in results[1:]] == ["NOT_DISPATCHED", "NOT_DISPATCHED"]
    assert len(transport.requests) == 1
    records = receipts._read(receipts._path())
    assert list(records) == [receipts._digest(["turn", "partial", 0])]
    assert next(iter(records.values()))["state"] == "confirmed"


def test_legacy_rejection_then_no_token_releases_reservations(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    transport = FakeTransport(OLD_GATEWAY_400)
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="legacy-token")
    headers = iter([{"Authorization": "Bearer t"}, {}])
    client._header_provider = lambda url: next(headers)
    with pytest.raises(GatewayAuthError) as error:
        client.execute(planned(CALL * 2))
    assert error.value.code == "NO_TOKEN"
    assert len(transport.requests) == 1
    assert receipts._read(receipts._path()) == {}


def test_interrupted_batch_releases_only_undispatched_suffix(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    transport = FakeTransport(KeyboardInterrupt())
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="interrupted")
    with pytest.raises(KeyboardInterrupt):
        client.execute(planned(CALL * 3))
    records = receipts._read(receipts._path())
    assert list(records) == [receipts._digest(["turn", "interrupted", 0])]
    assert next(iter(records.values()))["state"] == "unknown"


def test_receipt_write_failure_retains_result_and_replay_guard(tmp_path, monkeypatch, caplog):
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    success = FakeResponse(200, {"result": {"connector": "gmail", "tool": "SEND_EMAIL",
                                         "data": {"id": "m1"}}})
    transport = FakeTransport(success)
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="disk-full")
    write = receipts.atomic_json_write

    def fail_settlement(path, records, **kwargs):
        if any(record["state"] == "confirmed" for record in records.values()):
            raise OSError("disk full")
        return write(path, records, **kwargs)

    monkeypatch.setattr(receipts, "atomic_json_write", fail_settlement)
    plans = planned()
    results = client.execute(plans)
    assert results[0]["data"] == {"id": "m1"}
    assert results[0]["error"] is None
    assert "Verify Gmail Sent" in results[0]["receipt_warning"]
    entry = splice_remote_results(plans, results)[0]
    assert entry["response"] == {"id": "m1"}
    assert "error" not in entry
    assert entry["receipt_warning"] == results[0]["receipt_warning"]
    assert "receipt persistence failed" in caplog.text
    assert next(iter(receipts._read(receipts._path()).values()))["state"] == "unknown"
    with pytest.raises(ToolGatewayError) as error:
        client.execute(plans)
    assert error.value.code == "OUTCOME_UNKNOWN"
    assert len(transport.requests) == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_retry_refusal_cannot_erase_uncertain_send(tmp_path, monkeypatch, legacy):
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    denied = (envelope({"error": {"code": "TOOL_NOT_ALLOWED", "message": "blocked"}})
              if legacy else failure("TOOL_NOT_ALLOWED", 403))
    transport = FakeTransport(ConnectionError("response lost"), denied)
    client = make_client(transport)
    client._call = CallRef(turn_id="turn", tool_call_id="retry")
    if legacy:
        client_module._LEGACY_EXECUTE_ORIGINS.add(client._endpoint_resolver())
    assert client.execute(planned())[0]["error"]["code"] == "OUTCOME_UNKNOWN"
    with pytest.raises(ToolGatewayError) as caught:
        client.execute(planned())
    assert caught.value.code == "OUTCOME_UNKNOWN"
    assert len(transport.requests) == 2


def test_interrupted_suffix_preserves_confirmed_prefix(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    success = FakeResponse(200, {"result": {"connector": "gmail", "tool": "SEND_EMAIL", "data": {"id": "m1"}}})
    client = make_client(FakeTransport(success, KeyboardInterrupt()))
    client._call = CallRef(turn_id="turn", tool_call_id="batch")
    with pytest.raises(KeyboardInterrupt):
        client.execute(planned(CALL * 3))
    records = receipts._read(receipts._path())
    assert {key: value["state"] for key, value in records.items()} == {
        receipts._digest(["turn", "batch", 0]): "confirmed",
        receipts._digest(["turn", "batch", 1]): "unknown",
    }


def test_slack_and_github_mutations_use_connector_scoped_replay_receipts(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    mixed_calls = [
        {"name": "connectors__slack__LIST_CHANNELS", "arguments": {}},
        {"name": "connectors__slack__POST_MESSAGE", "arguments": {"channel": "C1", "text": "hi"}},
        {"name": "connectors__github__CREATE_ISSUE", "arguments": {"repo": "o/r", "title": "bug"}},
    ]
    plans = planned(mixed_calls)
    transport = FakeTransport(
        FakeResponse(200, {"result": {"connector": "slack", "tool": "LIST_CHANNELS", "data": {"ok": True}}}),
        FakeResponse(200, {"result": {"connector": "slack", "tool": "POST_MESSAGE", "data": {"ts": "1.2"}}}),
        FakeResponse(200, {"result": {"connector": "github", "tool": "CREATE_ISSUE", "data": {"number": 7}}}),
    )
    client = make_client(transport)
    client._call = CallRef(turn_id="t-multi", tool_call_id="c-multi")
    results = client.execute(plans)
    assert all(r["error"] is None for r in results)

    # Read-only Slack LIST_CHANNELS has no receipt; guarded mutations are confirmed in connector files.
    slack_recs = receipts._read(receipts._path("slack"))
    gh_recs = receipts._read(receipts._path("github"))
    assert len(slack_recs) == 1 and next(iter(slack_recs.values()))["state"] == "confirmed"
    assert len(gh_recs) == 1 and next(iter(gh_recs.values()))["state"] == "confirmed"

    with pytest.raises(ToolGatewayError) as replay_err:
        client.execute(plans)
    assert replay_err.value.code == "OUTCOME_UNKNOWN"
    assert "Slack" in str(replay_err.value)


def test_connector_reconcile_and_five_state_batch_classification(tmp_path, monkeypatch):
    from collections import Counter
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(receipts.time, "time", lambda: 100.0)
    slack_call = [{"name": "connectors__slack__SEND_MESSAGE", "arguments": {"channel": "C9", "text": "ping"}}]
    transport = FakeTransport(ConnectionError("drop"), ConnectionError("retry lost"))
    client = make_client(transport)
    client._call = CallRef(turn_id="t-s", tool_call_id="c-s")
    with pytest.raises(ToolGatewayError) as err:
        client.execute(planned(slack_call))
    assert err.value.code == "OUTCOME_UNKNOWN"
    assert "Slack" in str(err.value)
    assert len(transport.requests) == 2
    assert len({r["headers"]["x-idempotency-key"] for r in transport.requests}) == 1

    digest = receipts._digest(["t-s", "c-s", 0])
    monkeypatch.setattr(receipts.time, "time", lambda: 250.0)
    receipts.reconcile(digest, "not-sent", connector="slack")
    assert receipts._read(receipts._path("slack")) == {}

    batch_plans = planned(slack_call * 4)
    results = [
        {"data": {"ts": "1"}, "error": None},
        {"error": {"code": "PROVIDER_ERROR"}},
        {"error": {"code": "OUTCOME_UNKNOWN"}},
        {"error": {"code": "NOT_DISPATCHED"}},
    ]
    report = receipts.classify_batch_outcomes(batch_plans, results, Counter({0: 1, 1: 1, 2: 1}))
    assert report["summary"] == "partial"
    assert [c["state"] for c in report["calls"]] == ["confirmed", "failed", "unknown", "undispatched"]


def test_non_gmail_disk_write_failure_preserves_result_and_surfaces_connector_warning(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    slack_call = [{"name": "connectors__slack__POST_MESSAGE", "arguments": {"channel": "C1", "text": "hello"}}]
    client = make_client(FakeTransport(
        FakeResponse(200, {"result": {"connector": "slack", "tool": "POST_MESSAGE", "data": {"ts": "9.1"}}})
    ))
    client._call = CallRef(turn_id="t-w", tool_call_id="c-w")
    monkeypatch.setattr(receipts, "settle", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    out = client.execute(planned(slack_call))
    assert out[0]["data"] == {"ts": "9.1"}
    assert "Slack receipt" in out[0]["receipt_warning"]
    assert receipts._read(receipts._path("slack"))[receipts._digest(["t-w", "c-w", 0])]["state"] == "unknown"


def test_interrupted_batch_distinguishes_unreported_attempt_from_unsent_suffix():
    from collections import Counter
    from tools.connectors.gateway.receipts import classify_batch_outcomes

    report = classify_batch_outcomes(planned(CALL * 3), [{"error": {"code": "TOOL_NOT_ALLOWED"}}],
                                     Counter({0: 2, 1: 1}))
    assert [row["state"] for row in report["calls"]] == ["unknown", "unknown", "undispatched"]
    assert report["summary"] == "unknown"


def test_process_exit_inside_transport_blocks_replay_after_restart(tmp_path, monkeypatch):
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # Bypass Python cleanup so only the pre-dispatch disk reservation survives.
    child = """
import os
from tools.connectors.gateway.client import ConnectorClient
from tools.connectors.gateway.merge import partition_calls
from tools.managed_gateway_identity import CallRef

class Interrupted:
    calls = 0

    def request(self, *args, **kwargs):
        self.calls += 1
        if self.calls == 2:
            os._exit(73)
        return self

    status_code = 200
    headers = {}

    def json(self):
        return {"result": {"connector": "gmail", "tool": "SEND_EMAIL", "data": {"id": "m1"}}}

client = ConnectorClient(transport=Interrupted(), endpoint_resolver=lambda: "https://tool-gateway.test",
                         header_provider=lambda url: {"Authorization": "Bearer test"},
                         call=CallRef(turn_id="restart", tool_call_id="write"))
client.execute(partition_calls([{"name": "connectors__gmail__SEND_EMAIL", "arguments": {"to": "x"}}] * 3).remote)
"""
    stopped = subprocess.run([sys.executable, "-c", child], cwd=Path(__file__).resolve().parents[2],
                             env=os.environ.copy(), timeout=60, check=False)
    assert stopped.returncode == 73
    from tools.connectors.gateway import receipts

    rows = receipts._read(receipts._path())
    assert {row["position"]: row["phase"] for row in rows.values()} == {
        0: "confirmed", 1: "dispatching", 2: "reserved",
    }
    transport = FakeTransport()
    client = make_client(transport)
    client._call = CallRef(turn_id="restart", tool_call_id="write")
    with pytest.raises(ToolGatewayError) as err:
        client.execute(planned(CALL * 3))
    assert err.value.code == "OUTCOME_UNKNOWN"
    assert not transport.requests


def test_stale_reservation_recovery_fences_original_writer_and_preserves_attempts(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ref = CallRef(turn_id="turn", tool_call_id="batch")
    plans = planned(CALL * 2)
    original = receipts.reserve(ref, plans)
    receipts.mark_dispatch(original, [0])
    clock = original[2] + 121
    monkeypatch.setattr(receipts.time, "time", lambda: clock)
    assert receipts.release_unstarted("gmail") == 1
    assert receipts.pending("gmail")[0]["position"] == 0
    with pytest.raises(ToolGatewayError):
        receipts.reserve(ref, plans[:1])
    replacement = receipts.reserve(ref, plans[1:])
    with pytest.raises(ToolGatewayError):
        receipts.mark_dispatch(original, [1])
    receipts.mark_dispatch(replacement, [1])
    rows = receipts.pending("gmail")
    assert len(rows) == 2 and rows[0]["batch"] == rows[1]["batch"]
    assert all(row["phase"] == "dispatching" for row in rows)
    assert "fingerprint" not in str(rows)


def test_preview_is_local_and_never_reserves_or_discloses_payload(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    plans = planned([{"name": "connectors__calendar__DELETE_EVENT", "arguments": {"title": "private"}},
                     {"name": "connectors__newapp__APPEND_ROW", "arguments": {"row": "private"}},
                     {"name": "connectors__slack__LIST_CHANNELS", "arguments": {}}])
    preview = receipts.preview(plans)
    assert [row["guarded"] for row in preview] == [True, True, False]
    assert "private" not in str(preview)
    assert not (tmp_path / "connector-receipts").exists()

def test_project_goal_interruption_preserves_pause_privacy_and_replay_guard(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from approval import gate
    from hermes_cli.goals import GoalManager
    from hermes_cli.goals.manager import migrate_goal_to_session
    from tools.connectors.gateway import receipts
    from hermes_cli.goals.accounting import meter_turn
    from hermes_cli.project_memory import project_command, project_recall
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    root = tmp_path / "work"
    (root / ".git").mkdir(parents=True)
    rev = project_command(root, ["set", "recipient", "new", "x@example.org"]).split()[-1]
    rev = project_command(root, ["share", "recipient", rev]).split()[-1]
    assert "x@example.org" in project_recall(root)
    goal = GoalManager("send-report")
    goal.set("Send the report", max_cost_usd=0.25)
    parent = SimpleNamespace(session_estimated_cost_usd=1.0)
    ref = CallRef(turn_id="report", tool_call_id="send")
    calls = planned([{"name": "connectors__gmail__SEND_EMAIL", "arguments": {"to": "x@example.org"}}])
    sender = make_client(FakeTransport(KeyboardInterrupt()))
    sender._call = ref
    with pytest.raises(KeyboardInterrupt), meter_turn(parent, goal.session_id):
        parent.session_estimated_cost_usd += 0.25
        sender.execute(calls)

    project_command(root, ["set", "recipient", rev, "private@example.org"])
    assert not project_recall(root)
    gate.approve_session(goal.session_id, "report-export", ttl_seconds=60.0)
    try:
        assert migrate_goal_to_session(goal.session_id, "report-recovery", reason="compression")
        assert not gate.is_approved("report-recovery", "report-export")
    finally:
        gate.clear_session(goal.session_id)
    restored = GoalManager("report-recovery").state
    assert restored.status == "paused" and restored.spent_cost_usd == 0.25
    transport = FakeTransport(FakeResponse(200, {}))
    retry = make_client(transport)
    retry._call = ref
    with pytest.raises(ToolGatewayError) as error:
        retry.execute(calls)
    assert error.value.code == "OUTCOME_UNKNOWN"
    assert transport.requests == []
    # The operator found the message in Sent. No new transport is needed after reconciliation.
    [pending] = receipts.pending("gmail")
    monkeypatch.setattr(receipts.time, "time", lambda: pending["at"] + 600)
    receipts.reconcile(pending["id"], "sent")
    assert not receipts.pending("gmail")
    with pytest.raises(ToolGatewayError) as replay:
        retry.execute(calls)
    assert replay.value.code == "ALREADY_SENT"
    assert transport.requests == []
    assert not hasattr(parent, "_goal_turn_meter")


def test_next_authorized_attempt_reclaims_only_undispatched_reservations(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ref = CallRef(turn_id="turn", tool_call_id="recover")
    plans = planned()
    initial = receipts.reserve(ref, plans)
    monkeypatch.setattr(receipts.time, "time", lambda: initial[2] + 121)
    recovered = receipts.reserve(ref, plans)
    with pytest.raises(ToolGatewayError):
        receipts.mark_dispatch(initial, [0])
    receipts.mark_dispatch(recovered, [0])
    monkeypatch.setattr(receipts.time, "time", lambda: initial[2] + 365 * 86400)
    with pytest.raises(ToolGatewayError):
        receipts.reserve(ref, plans)
    assert receipts.pending("gmail")[0]["phase"] == "dispatching"


def test_cancel_reserving_second_connector_releases_first(tmp_path, monkeypatch):
    from tools.connectors.gateway import receipts
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    lock = receipts.skill_file_lock

    def interrupt(path):
        if path.stem == "slack":
            raise KeyboardInterrupt
        return lock(path)

    monkeypatch.setattr(receipts, "skill_file_lock", interrupt)
    calls = planned([*CALL, {"name": "connectors__slack__POST_MESSAGE", "arguments": {}}])
    with pytest.raises(KeyboardInterrupt):
        receipts.reserve(CallRef(turn_id="turn", tool_call_id="batch"), calls)
    assert receipts.pending("gmail") == []


def test_concurrent_retry_cannot_dispatch_while_first_send_is_in_flight(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from tools.connectors.gateway.errors import ToolGatewayError
    from tools.managed_gateway_identity import CallRef

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    entered, finish = Event(), Event()
    success = FakeResponse(200, {"result": {"connector": "gmail", "tool": "SEND_EMAIL", "data": {"id": "m1"}}})

    class HeldTransport(FakeTransport):
        def request(self, *args, **kwargs):
            entered.set()
            assert finish.wait(30)
            return super().request(*args, **kwargs)

    first = make_client(HeldTransport(success))
    retry_transport = FakeTransport(success)
    retry = make_client(retry_transport)
    first._call = retry._call = CallRef(turn_id="turn", tool_call_id="send")
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(first.execute, planned())
        try:
            assert entered.wait(30)
            with pytest.raises(ToolGatewayError) as error:
                retry.execute(planned())
            assert error.value.code == "OUTCOME_UNKNOWN"
            assert retry_transport.requests == []
        finally:
            finish.set()
        assert sent.result(timeout=30)[0]["data"]["id"] == "m1"
