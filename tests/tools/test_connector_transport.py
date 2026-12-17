"""Verify the credential boundary at Requests' prepared HTTP request."""

import traceback

import pytest
import requests

from tools.connectors.gateway.client import ConnectorClient
from tools.connectors.gateway.errors import ToolGatewayError
from tools.connectors.portal.client import PortalConnectorClient


@pytest.mark.parametrize("portal", [True, False])
def test_credentials_stay_on_the_intended_attempt(monkeypatch, portal):
    seen = []

    def send(self, request, **kwargs):
        seen.append((request.method, request.url, request.headers.get("Authorization"), kwargs["allow_redirects"]))
        raise requests.ConnectionError("sensitive diagnostic")

    monkeypatch.setattr(requests.sessions, "get_netrc_auth", lambda url: ("ambient", "password"))
    monkeypatch.setattr(requests.Session, "send", send)
    cls = PortalConnectorClient if portal else ConnectorClient
    client = cls(endpoint_resolver=lambda: "https://service.test", header_provider=lambda _: {"Authorization": "Bearer example"})
    with pytest.raises(ToolGatewayError) as caught:
        if portal:
            client.rename_account("work", "primary")
        else:
            client.account_status("work")
    method, path = ("PATCH", "/api/v1") if portal else ("GET", "/v1")
    assert seen and set(seen) == {(method, f"https://service.test{path}/connectors/accounts/work", "Bearer example", False)}
    assert "sensitive diagnostic" not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("endpoint", ["http://remote.test", "https://u@service.test", "https://service.test?a=1"])
def test_checks_origin_before_resolving_credentials(endpoint):
    client = PortalConnectorClient(endpoint_resolver=lambda: endpoint, header_provider=lambda _: pytest.fail("read secret"))
    with pytest.raises(ToolGatewayError):
        client.list_accounts()


@pytest.mark.parametrize("account", ["", "..", "a/b", "a?b", "a%2fb", "a#b"])
def test_account_is_one_path_component(account):
    for cls in (ConnectorClient, PortalConnectorClient):
        client = cls(endpoint_resolver=lambda: "https://service.test", header_provider=lambda _: pytest.fail("read secret"))
        with pytest.raises(ToolGatewayError):
            if isinstance(client, ConnectorClient):
                client.account_status(account)
            else:
                client.delete_account(account)
