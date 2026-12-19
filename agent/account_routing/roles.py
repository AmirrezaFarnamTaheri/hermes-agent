"""Bind pool selection to the invocation, preserving the role across retries."""

from contextlib import contextmanager
from contextvars import ContextVar


_role = ContextVar("credential_role", default="")


@contextmanager
def routing_role(role: str):
    token = _role.set(_role.get() or role)
    try:
        yield
    finally:
        _role.reset(token)


def role_policy(provider: str) -> dict:
    from agent.credential_pool.providers import _load_config_safe

    if not (role := _role.get()):
        return {}
    routes = (_load_config_safe() or {}).get("credential_pool_roles") or {}
    return routes.get(provider, {}).get(role, {})


def restrict(entries, allowed):
    from agent.account_health.identity import account_id

    return [entry for entry in entries if account_id(entry) in allowed] if allowed else entries
