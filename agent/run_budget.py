"""Per-turn model admission shared by a root agent and its in-process delegates."""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
import threading
from collections.abc import Callable, Iterator
from decimal import Decimal, InvalidOperation
from typing import Any

from agent.usage_pricing import CanonicalUsage, estimate_usage_cost, normalize_usage, with_served_service_tier

logger = logging.getLogger(__name__)


class RunBudgetExceeded(RuntimeError):
    """Local admission denial, never a provider failure or a reason to retry."""


class RunBudget:
    def __init__(self, tokens: int | None = None, usd: Decimal | None = None):
        self.tokens = tokens
        self.usd = usd
        self._tokens = self._pending_tokens = 0
        self._usd = self._pending_usd = Decimal(0)
        self._lock = threading.Lock()
        self._owner_pid = os.getpid()
        self._failed_attempts = 0

    @classmethod
    def from_limits(cls, tokens: int | None, usd: float | None) -> RunBudget | None:
        if tokens is None and usd is None:
            return None
        if tokens is not None and (type(tokens) is not int or tokens <= 0):
            raise ValueError("agent.run_budget_tokens must be a positive integer or null")
        try:
            amount = Decimal(str(usd)) if usd is not None else None
        except InvalidOperation as exc:
            raise ValueError("agent.run_budget_usd must be a positive amount or null") from exc
        if amount is not None and (not amount.is_finite() or amount <= 0):
            raise ValueError("agent.run_budget_usd must be a positive amount or null")
        return cls(tokens, amount)

    def snapshot(self) -> dict[str, int | float | None]:
        with self._lock:
            return {"tokens": self._tokens, "reserved_tokens": self._pending_tokens,
                    "estimated_usd": float(self._usd) if self.usd is not None else None,
                    "reserved_usd": float(self._pending_usd) if self.usd is not None else None}

    def _price(self, agent: Any, usage: CanonicalUsage) -> Decimal | None:
        if self.usd is None:
            return Decimal(0)
        return estimate_usage_cost(
            agent.model, usage, provider=agent.provider, base_url=agent.base_url,
            api_key=getattr(agent, "api_key", ""),
        ).amount_usd

    def _reserve(self, tokens: int, usd: Decimal) -> None:
        if os.getpid() != self._owner_pid:
            raise RunBudgetExceeded("A forked worker cannot spend a copied run budget.")
        with self._lock:
            if self._failed_attempts >= 5:
                raise RunBudgetExceeded("Five consecutive model attempts failed. Stopped the shared run.")
            if self.tokens is not None and self._tokens + self._pending_tokens + tokens > self.tokens:
                raise RunBudgetExceeded("Shared run token budget would be exceeded. Stopped before the model call.")
            if self.usd is not None and self._usd + self._pending_usd + usd > self.usd:
                raise RunBudgetExceeded("Shared run USD budget would be exceeded. Stopped before the model call.")
            self._pending_tokens += tokens
            self._pending_usd += usd

    def dispatch(self, agent: Any, request: dict, call: Callable[[], Any]) -> Any:
        """Hold estimated capacity across a single attempt without locking the network call."""
        with self.attempt(agent, request) as responses:
            verdict = call()
            responses.append(verdict.response)
            return verdict

    @contextmanager
    def attempt(self, agent: Any, request: dict) -> Iterator[list[Any]]:
        """Hold one reservation across either a sync or async provider call."""
        # chat_completion_helpers imports turn_context, which constructs this ledger.
        from agent.chat_completion_helpers import estimate_request_context_tokens

        output = max((value for key in ("max_tokens", "max_output_tokens", "max_completion_tokens")
                      if type(value := request.get(key)) is int and value > 0), default=0)
        estimate = CanonicalUsage(input_tokens=max(1, estimate_request_context_tokens(request)),
                                  output_tokens=output)
        price = self._price(agent, estimate)
        if price is None:
            raise RunBudgetExceeded("Cannot price this model for the shared run USD budget. Stopped before the model call.")
        self._reserve(estimate.total_tokens, price)
        tokens, cost = 0, Decimal(0)
        try:
            responses: list[Any] = []
            yield responses
            tokens, cost = estimate.total_tokens, price
            response = responses[0]
            usage = normalize_usage(getattr(response, "usage", None), provider=agent.provider, api_mode=agent.api_mode)
            if usage.total_tokens > 0:
                tokens = usage.total_tokens
                actual = self._price(agent, with_served_service_tier(usage, response))
                if actual is not None:
                    cost = actual
            logger.info("Run budget session=%s model=%s tokens=%d usd=%s", agent.session_id,
                        agent.model, tokens, cost if self.usd is not None else "untracked")
        finally:
            with self._lock:
                self._failed_attempts = 0 if responses else self._failed_attempts + 1
                self._pending_tokens -= estimate.total_tokens
                self._pending_usd -= price
                self._tokens += tokens
                self._usd += cost

def usage_budget(agent: Any) -> dict:
    """Only the owning turn reports its shared budget; omit it for delegates."""
    budget = getattr(agent, "_run_budget", None)
    if not isinstance(budget, RunBudget) or getattr(agent, "_inherited_run_budget", None):
        return {}
    return {"turn_budget": {**budget.snapshot(), "token_limit": budget.tokens,
                            "usd_limit": float(budget.usd) if budget.usd is not None else None}}


_active: ContextVar[RunBudget | None] = ContextVar("active_run_budget", default=None)


@contextmanager
def turn_budget(agent: Any) -> Iterator[None]:
    budget = getattr(agent, "_inherited_run_budget", None) or _active.get() or RunBudget.from_limits(
        getattr(agent, "run_budget_tokens", None), getattr(agent, "run_budget_usd", None),
    )
    agent._run_budget = budget
    token = _active.set(budget)
    try:
        yield
    finally:
        _active.reset(token)


@contextmanager
def auxiliary_attempt(client: Any, provider: str | None, api_mode: str | None,
                      request: dict) -> Iterator[list[Any]]:
    budget = _active.get()
    if budget is None:
        yield []
        return
    if request.get("stream"):
        raise RunBudgetExceeded("Raw auxiliary streams cannot settle a shared run budget.")
    route = SimpleNamespace(model=request.get("model", ""), provider=provider or "",
                            base_url=str(getattr(client, "base_url", "") or ""),
                            api_mode=api_mode or "chat_completions", session_id="auxiliary")
    with budget.attempt(route, request) as responses:
        yield responses
