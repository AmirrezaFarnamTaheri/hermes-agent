"""Configuration and availability gate for connector tools.

Availability fails closed; the gateway remains authoritative for entitlement and route availability.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from hermes_cli import config as profile_config
from hermes_cli.config_store import ConfigStore
from hermes_cli.config_read_errors import FailedConfigRead
from tools.connectors.gateway.errors import ToolGatewayError

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_CALLS_PER_DISPATCH",
    "ConnectorConfig",
    "connector_allowed",
    "connector_denial",
    "connectors_available",
    "ensure_guest_identity",
    "guest_identity_pending",
    "load_config",
]

# Context cap, not a wire limit; the gateway batch cap is deliberately unreachable.
MAX_CALLS_PER_DISPATCH = 10

_FALSE_STRINGS = frozenset({"false", "0", "no", "off", ""})


@dataclass(frozen=True)
class ConnectorConfig:

    enabled: bool = True
    # Hosted apps this profile (agent) may not see or call, though the account has them connected.
    disabled_connectors: frozenset[str] = frozenset()
    config_unreadable: bool = False
    tool_grants: Optional[dict[str, int]] = None

    @classmethod
    def from_raw(cls, raw: Any) -> ConnectorConfig:
        """Absent settings use defaults. An invalid policy never grants access."""
        if raw is None:
            return cls()
        if isinstance(raw, bool):
            return cls(enabled=raw)
        if isinstance(raw, dict):
            grants = raw.get("tool_grants")
            if "tool_grants" in raw and not _valid_grants(grants):
                return cls(enabled=False, config_unreadable=True)
            enabled = str(raw.get("enabled", True)).strip().lower()
            off = raw.get("disabled_connectors", [])
            if isinstance(off, str):
                off = off.split(",")
            if (enabled in _FALSE_STRINGS | {"true", "1", "yes", "on"}
                    and isinstance(off, list) and all(isinstance(item, str) for item in off)):
                return cls(enabled=enabled not in _FALSE_STRINGS,
                           tool_grants=grants,
                           disabled_connectors=frozenset(item.strip().lower() for item in off if item.strip()))
        return cls(enabled=False, config_unreadable=True)


def _valid_grants(grants: Any) -> bool:
    return isinstance(grants, dict) and all(
        isinstance(key, str) and key.count("/") == 1 and all(key.split("/"))
        and type(expiry) is int and expiry > 0
        for key, expiry in grants.items()
    )


class ConnectorDenied(ToolGatewayError):
    def __init__(self, denial: dict[str, str]):
        super().__init__(denial["message"], code=denial["code"])
        self.denial = denial


def require_connector(connector: str, tool: Optional[str] = None) -> None:
    if denied := connector_denial(connector, tool=tool, dispatch=True):
        raise ConnectorDenied(denied)


def connector_denial(connector: Any, *, cfg: Optional[ConnectorConfig] = None,
                     tool: Optional[str] = None, dispatch: bool = False) -> Optional[dict[str, str]]:
    """Return an error payload dict when *connector* is not authorized to run, else ``None``."""
    resolved = cfg if cfg is not None else load_config()
    name = str(connector or "").strip()
    slug = name.lower()
    if resolved.config_unreadable:
        return {
            "code": "CONNECTOR_CONFIG_UNREADABLE",
            "connector": name,
            "message": f"Profile configuration could not be read; refusing {name or 'connector'} execution.",
            "hint": "Fix or restore the active profile's config.yaml before retrying.",
        }
    if not resolved.enabled:
        return {
            "code": "CONNECTORS_DISABLED",
            "connector": name,
            "message": "Hosted connectors are disabled for this profile.",
            "hint": "Enable tools.connectors in the active profile's config.yaml if this integration should run.",
        }
    if slug in resolved.disabled_connectors:
        return {
            "code": "CONNECTOR_OFF_FOR_AGENT",
            "connector": name,
            "message": f"The {name} app is turned off for this agent, so it cannot be used here.",
            "hint": "Do not retry under any other name. Only the user can turn it on for this agent, "
                    "in its Connections settings.",
        }
    if tool is not None and resolved.tool_grants is not None:
        scope = f"{slug}/{tool}"
        allowed = resolved.tool_grants.get(scope, 0) > time.time()
        if dispatch or not allowed:
            logger.info("connector grant %s scope=%s", "dispatch" if allowed else "denied",
                        hashlib.sha256(scope.encode()).hexdigest()[:16])
        if not allowed:
            return {"code": "CONNECTOR_TOOL_DENIED", "connector": name,
                    "message": "No active tool grant for this profile. Do not retry."}
    return None


def connector_allowed(connector: Any) -> bool:
    """Whether the active profile may use this hosted app. Fails closed when configuration is unreadable."""
    return connector_denial(connector) is None


def set_connector_allowed(connector: str, allowed: bool) -> None:
    """Turn one hosted app on or off for the active profile only. The read and the write share the
    config mutation lock, and on a local file the write is checked against the version read, retried
    on a conflict, so two switches at once (in this process or the CLI beside it) keep both entries.
    A bare ``tools.connectors: false`` is kept as ``enabled: false``, never widened to the enabled default."""
    from hermes_cli.config_backend import (  # health: allow PLC0415 -- config backend stays off this module's import path
        CONFIG_MUTATION_LOCK, ConfigVersionConflictError, supports_file_tooling)

    slug = connector.strip().lower()
    store = ConfigStore.active()
    for _attempt in range(5):
        with CONFIG_MUTATION_LOCK:
            cas = supports_file_tooling()
            version = store.cas_version() if cas else None
            tools = store.read_unbuffered().get("tools")
            raw = tools.get("connectors") if isinstance(tools, dict) else None
            config = ConnectorConfig.from_raw(raw)
            off = set(config.disabled_connectors)
            off.discard(slug) if allowed else off.add(slug)
            change = ({"tools.connectors.disabled_connectors": sorted(off)} if isinstance(raw, dict)
                      else {"tools.connectors": {"enabled": config.enabled, "disabled_connectors": sorted(off)}})
            try:
                if cas:
                    store.patch_keys(set_keys=change, expected_version=version)
                else:
                    store.patch_keys(set_keys=change)
                return
            except ConfigVersionConflictError:
                continue
    raise ConfigVersionConflictError()


def load_config() -> ConnectorConfig:
    try:
        # Merging defaults replaces an explicit null section with enabled settings.
        raw = profile_config.read_raw_config_readonly()
        tools_raw = raw.get("tools", {})
        if (isinstance(raw, FailedConfigRead) or not isinstance(tools_raw, dict)
                or tools_raw.get("connectors", True) is None):
            return ConnectorConfig(enabled=False, config_unreadable=True)
        cfg = profile_config.load_config_readonly()
        if isinstance(cfg, dict) and not isinstance(cfg, FailedConfigRead):
            tools = cfg.get("tools", {})
            if isinstance(tools, dict) and tools.get("connectors", True) is not None:
                settings = tools.get("connectors")
                raw_settings = tools_raw.get("connectors")
                if isinstance(raw_settings, dict) and "tool_grants" in raw_settings:
                    if not isinstance(settings, dict):
                        return ConnectorConfig(enabled=False, config_unreadable=True)
                    settings = {**settings, "tool_grants": raw_settings["tool_grants"]}
                return ConnectorConfig.from_raw(settings)
    except Exception as exc:  # health: allow BLE001 -- backend exceptions must deny access without logging raw profile text
        logger.warning("Cannot read connector policy (%s)", type(exc).__name__)
    return ConnectorConfig(enabled=False, config_unreadable=True)


def managed_tools_rolled_out() -> bool:
    """The portal has enabled connectors for this account.

    The gateway answers 404 to every ``/v1/connectors`` route for an account the portal has not
    enabled, and 404 is indistinguishable from "dark" by design. Paid access or a free tool pool
    says nothing about that, so entitlement is the wrong predicate here: the portal mints its
    answer onto the token as ``managed_tools`` and this reads only that. A token minted before
    the claim existed carries none and reads as not enabled."""
    from hermes_cli.nous_account import get_nous_portal_account_info

    account_info = get_nous_portal_account_info()
    return bool(account_info.logged_in) and account_info.managed_tools_rolled_out


def connectors_available(
    config_loader: Optional[Callable[[], ConnectorConfig]] = None,
    entitlement_check: Optional[Callable[[], bool]] = None,
) -> bool:
    """Fail closed so availability failures do not become model-visible errors.

    The one gate for the connectors surface, and the tool's ``check_fn``: outside it the tool is
    not in the schema at all, so the model never narrates a gateway 404 to a user the portal has
    not enabled. Free-tier identities are always in, and so is a user with no identity who may get
    one; accounts are in only when the portal says so via the token claim."""
    try:
        resolved_loader = config_loader or load_config
        if not resolved_loader().enabled:
            return False
        if entitlement_check is None:
            from hermes_cli.anon_auth import is_guest_state
            from tools.managed_tool_gateway import _read_nous_provider_state

            # Availability must not mint or refresh an identity.
            if is_guest_state(_read_nous_provider_state()) or guest_identity_pending():
                return True

            entitlement_check = managed_tools_rolled_out
        return bool(entitlement_check())
    except Exception as e:
        logger.debug("Connector availability check failed: %s", e)
        return False


def guest_identity_pending() -> bool:
    """No Nous identity or bearer yet, and a guest one may be created (``nous.guest`` is not false
    and no earlier mint was refused for good). No network: this feeds the ``check_fn``."""
    from hermes_cli.anon_auth import guest_allowed, last_mint_failure
    from tools.managed_tool_gateway import _read_nous_provider_state, peek_nous_access_token

    if not guest_allowed() or _read_nous_provider_state() is not None or peek_nous_access_token():
        return False
    failure = last_mint_failure()
    return not failure or bool(failure["retryable"])


_SETUP_FAILED = "Hosted connectors could not be set up. "


def guest_setup_failure() -> Optional[str]:
    """The last failed guest creation for this profile, worded with the wait still left, or None."""
    from hermes_cli.anon_auth import anon_failure_copy, last_mint_failure

    if not (failure := last_mint_failure()):
        return None
    return _SETUP_FAILED + anon_failure_copy(failure["error_code"], retry_after=failure["retry_after"])


def ensure_guest_identity() -> Optional[str]:
    """Create the guest identity on the first hosted connector action, synchronously.

    Returns None when an identity exists or was just created, else the failure copy for the model:
    a refusal, a rate limit or an unreachable portal, with the wait when there is one."""
    if not guest_identity_pending():
        return None
    from hermes_cli.anon_auth import ensure_portal_identity
    from hermes_cli.auth_constants import AuthError

    try:
        if ensure_portal_identity(explicit=True) is not None:
            return None
    except AuthError as exc:
        return _SETUP_FAILED + str(exc)
    return guest_setup_failure() or _SETUP_FAILED + "Try again shortly."


def operation_session_key(session_id: Optional[str]) -> str:
    """The key an operation is registered under: the gateway session key the RPCs look up by
    (``HERMES_SESSION_KEY``), falling back to the agent's session id where no gateway bound one.
    The agent id alone is wrong on the desktop: compaction rotates it mid-turn while the gateway
    key stays, and a card keyed by the old id can no longer be driven."""
    from gateway.session_context import get_session_env

    return get_session_env("HERMES_SESSION_KEY", "") or str(session_id or "")


def session_platform() -> str:
    from gateway.session_context import get_session_env

    platform = get_session_env("HERMES_SESSION_PLATFORM", "") or get_session_env("HERMES_SESSION_SOURCE", "")
    return str(platform or "").strip().lower()
