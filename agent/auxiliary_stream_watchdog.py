"""No-progress watchdog for streamed chat-completions auxiliary calls (#100501).

The consumer blocks inside the SDK's chunk iterator, so a silent stream is only noticed when the
httpx read timeout (the full auxiliary request budget, >= 300s for compression) expires; the host
compression wait gives up first and the attempt dies with no fallback. The window is enforced from a
Timer that only ``shutdown()``s this attempt's socket: that is FD-safe from a stranger thread
(#70773), wakes the owner's blocked read, and the owner still closes the stream in its ``finally``
so the pool drops the dead connection instead of recycling it.
"""

from __future__ import annotations

import inspect
import os
import threading
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, Optional

from agent.sleep_clock import awake_seconds


def _stream_socket(stream: Any) -> Any:
    """The raw socket under an SDK chunk stream (``stream.response`` is the ``httpx.Response``)."""
    from agent.agent_runtime_helpers import _socket_from_response
    response = getattr(stream, "response", None)
    return _socket_from_response(response) if response is not None else None


def _close_chunk_stream(chunks: Any, *, allow_aclose: bool = False) -> Any:
    """Best-effort ``close()`` (or ``aclose()``); returns a pending awaitable or None."""
    close_fn = getattr(chunks, "close", None) or (
        getattr(chunks, "aclose", None) if allow_aclose else None)
    if not callable(close_fn):
        return None
    try:
        result = close_fn()
    except Exception:
        return None
    return result if inspect.isawaitable(result) else None


class ChatStreamWatchdog:
    """Re-armed by substantive chunks only. Silence before the first token is bounded by
    *first_token_window* (the main loop's stale patience: reasoning models think silently for
    minutes); ``None`` leaves it to the request timeout (a local server's silent prefill).
    Windows run on the awake clock, so time the computer spends asleep doesn't count."""

    def __init__(self, stream: Any, window: float, *, first_token_window: Optional[float] = None):
        self.window = window
        self.first_token_window = first_token_window
        self._started = awake_seconds()
        self._lock = threading.Lock()
        self._deadline: Optional[float] = None
        self._timer: Optional[threading.Timer] = None
        self._generation = 0
        self._done = False
        self.saw_progress = False
        self.fired = False
        self.wake: threading.Event | None = None
        # Pin THIS attempt's socket now and retire the watchdog before the response hands its
        # connection back to the pool: a timer callback that already woke must never shut down a
        # pooled connection a later request has acquired (keepalive reuse).
        self._sock = _stream_socket(stream)
        self._fence_release(getattr(getattr(stream, "response", None), "stream", None))
        if first_token_window is not None:
            self._rearm(first_token_window)

    def _fence_release(self, body: Any) -> None:
        release = getattr(body, "close", None)
        if self._sock is None or not callable(release):
            return

        def fenced_release() -> None:
            with self._lock:
                self._done = True
            release()

        try:
            body.close = fenced_release
        except (AttributeError, TypeError):
            self._sock = None  # cannot fence the release: never shut down a socket we may not own

    def _rearm(self, window: float) -> None:
        # A pending timer re-checks the deadline when it fires; replace it only when the new
        # deadline is earlier (the first token swaps the long first-token window for the short one).
        previous, self._deadline = self._deadline, awake_seconds() + window
        if self._timer is None or (previous is not None and self._deadline < previous):
            if self._timer is not None:
                self._timer.cancel()
            self._schedule(window)

    def _schedule(self, delay: float) -> None:
        self._generation += 1
        self._timer = threading.Timer(max(delay, 0.0), self._fire, args=(self._generation,))
        self._timer.daemon = True
        self._timer.start()

    def progress(self) -> None:
        with self._lock:
            self.saw_progress = True
            if not self._done:
                self._rearm(self.window)

    def _fire(self, generation: int) -> None:
        # Decision and shutdown happen under the lock the fenced release takes, so a retired
        # attempt (or a timer superseded by ``_rearm`` after it already woke) never acts.
        with self._lock:
            if self._done or self._deadline is None or generation != self._generation:
                return
            remaining = self._deadline - awake_seconds()
            if remaining > 0:
                self._schedule(remaining)
                return
            self.fired = True
            if self._sock is not None:
                from agent.agent_runtime_helpers import _shutdown_socket
                _shutdown_socket(self._sock)
            if self.wake is not None:
                self.wake.set()

    def finish(self) -> None:
        with self._lock:
            self._done = True
            timer = self._timer
        if timer is not None:
            timer.cancel()

    def timeout_error(self) -> TimeoutError:
        """Zero-output stalls say "no-progress timeout" (same-provider retry stays allowed, see
        ``_should_skip_same_provider_retry``); a mid-stream stall goes straight to fallback."""
        elapsed = awake_seconds() - self._started
        if not self.saw_progress:
            return TimeoutError(
                f"Auxiliary chat stream produced no output within {self.first_token_window or 0:.1f}s "
                f"(no-progress timeout, {elapsed:.1f}s elapsed)")
        return TimeoutError(
            f"Auxiliary chat stream stalled: no new output for {self.window:.1f}s "
            f"({elapsed:.1f}s elapsed, timed out)")


def chat_stream_windows(client: Any, kwargs: dict, task: Optional[str]) -> tuple[float, Optional[float]]:
    """(inter-chunk window, first-token window) for a streamed chat-completions attempt. Between
    chunks: the Codex guard's window (``auxiliary.<task>.no_progress_timeout``, 60s default). Before
    the first token: the main loop's cloud stale patience for the routed provider (its explicit
    ``providers.<id>.stale_timeout_seconds``, else context-scaled with the reasoning-model floor), so
    a model thinking silently on a large prompt is not cut; local servers keep their silent prefill
    on the request timeout (None). Both are capped at the request timeout."""
    from agent.auxiliary_client import (
        _AUX_STREAM_NO_PROGRESS_TIMEOUT_SECONDS, _RELAY_AUX_CALL_CONTEXT, _get_task_no_progress_timeout)
    from agent.chat_completion_helpers import _cloud_stale_timeout_for
    from agent.process_transport import waits_like_local
    window = _get_task_no_progress_timeout(task or "") or _AUX_STREAM_NO_PROGRESS_TIMEOUT_SECONDS
    first = None
    provider = (_RELAY_AUX_CALL_CONTEXT.get() or {}).get("stream_provider") or ""
    if not waits_like_local(getattr(client, "base_url", ""), provider):
        route = SimpleNamespace(provider=provider, model=kwargs.get("model"))
        first = max(window, _cloud_stale_timeout_for(route, kwargs))
    timeout = kwargs.get("timeout")
    if isinstance(timeout, (int, float)) and timeout > 0:
        window = min(window, float(timeout))
        first = min(first, float(timeout)) if first is not None else None
    return window, first


def consume_chat_stream(chunks: Any, acc: Any, no_progress: Optional[tuple[float, Optional[float]]]) -> None:
    """Feed *chunks* into the accumulator *acc*. Under a ``(window, first_token_window)`` watchdog a
    silent stream raises TimeoutError, except after the terminal chunk: with finish_reason (and any
    usage) in hand a stall is teardown, so the completed response and its billed usage are kept."""
    watchdog = ChatStreamWatchdog(chunks, no_progress[0], first_token_window=no_progress[1]) if no_progress else None
    if os.name == "nt" and watchdog and watchdog._sock is not None:
        _consume_windows_stream(chunks, acc, watchdog)
    else:
        _read_and_close(chunks, acc, watchdog)
    if watchdog and watchdog.fired and not acc.finish_reason:
        raise watchdog.timeout_error()


def _read_and_close(chunks, acc, watchdog, feed_lock=None):
    guard = feed_lock or nullcontext()
    try:
        for chunk in chunks:
            with guard:
                if watchdog and watchdog.fired:
                    break
                if acc.feed(chunk) and watchdog:
                    watchdog.progress()
    except Exception:
        if not watchdog or not watchdog.fired:
            raise
    finally:
        if watchdog:
            watchdog.finish()
        _close_chunk_stream(chunks)


def _aux_worker_context(cancel_check):
    from contextlib import contextmanager
    from agent.local_prompt_progress import current_prompt_reading_hook, prompt_reading_hook
    from agent.auxiliary_client import (
        _aux_progress, _aux_dispatch, _aux_provider_response, _aux_stream_deadline,
        _aux_thread_local_hook, aux_progress_hook, aux_interrupt_protection, aux_stream_deadline,
    )

    # Context variables cross the thread boundary, thread-local stream hooks do not.
    progress_hook = getattr(_aux_progress, "hook", None)
    dispatch_hook = getattr(_aux_dispatch, "hook", None)
    provider_response_hook = getattr(_aux_provider_response, "hook", None)
    host_deadline = getattr(_aux_stream_deadline, "value", None)
    reading_hook = current_prompt_reading_hook()

    @contextmanager
    def restore():
        with (
            aux_progress_hook(progress_hook),
            _aux_thread_local_hook(_aux_dispatch, dispatch_hook),
            _aux_thread_local_hook(_aux_provider_response, provider_response_hook),
            aux_stream_deadline(host_deadline), prompt_reading_hook(reading_hook),
            aux_interrupt_protection(cancel_check=cancel_check),
        ):
            yield

    return restore()


def _consume_windows_stream(chunks, acc, watchdog):
    """Winsock shutdown does not wake a timed select. Let the reader own cleanup
    until its read returns, while the caller can retry at the stall deadline."""
    from agent.auxiliary_client import _capture_aux_cancel_check
    from agent.memory_provider import spawn_context_thread

    worker_context = _aux_worker_context(_capture_aux_cancel_check())

    wake = threading.Event()
    feed_lock = threading.Lock()
    errors = []

    def read():
        try:
            with worker_context:
                _read_and_close(chunks, acc, watchdog, feed_lock)
        except BaseException as exc:  # health: allow BLE001 -- re-raised on the waiting caller thread
            errors.append(exc)
        finally:
            wake.set()

    watchdog.wake = wake
    try:
        spawn_context_thread(read, name="aux-stream-reader").start()
    except RuntimeError:
        watchdog.finish()
        _close_chunk_stream(chunks)
        raise
    if not watchdog.fired:
        wake.wait()
    # Finish an in-flight feed before the caller reads terminal usage. Late
    # chunks see fired under the same lock and never mutate the accumulator.
    with feed_lock:
        if errors:
            raise errors[0]
