"""Single-hop HTTP for the gateway and Portal, separate from signed file transfers."""

import re
from urllib.parse import urlsplit

import requests

from tools.connectors.gateway.errors import GatewayAuthError, ToolGatewayError


def connector_origin(value: str) -> str:
    """Validate the configured destination before calling a credential provider."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise GatewayAuthError("Invalid connector endpoint", code="INVALID_ORIGIN") from None
    local_http = parts.scheme == "http" and host in {"127.0.0.1", "::1", "localhost"}
    if (
        not host or port == 0 or parts.username is not None
        or (parts.scheme != "https" and not local_http)
        or re.search(r"[\\?#\s\x00-\x1f\x7f]", value)
    ):
        raise GatewayAuthError("Invalid connector endpoint", code="INVALID_ORIGIN")
    return value.rstrip("/")


def account_segment(value: str) -> str:
    if value in {".", ".."} or not re.fullmatch(r"[a-zA-Z0-9._~-]+", value):
        raise ToolGatewayError("Invalid connector account ID", code="INVALID_ACCOUNT")
    return value


def _explicit_auth(request: requests.PreparedRequest) -> requests.PreparedRequest:
    # Suppress Requests' .netrc fallback even for an intentionally public request.
    return request


class ConnectorTransport:
    def __init__(self, *methods: str) -> None:
        self._methods = methods

    def request(
        self, method: str, url: str, *, headers: dict | None = None,
        json: dict | None = None, timeout: float | None = None,
    ) -> requests.Response:
        if method not in self._methods:
            raise ValueError("Unsupported connector method")
        return requests.request(
            method, url, headers=headers, json=json, timeout=timeout,
            auth=_explicit_auth, allow_redirects=False,
        )
