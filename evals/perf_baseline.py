"""Deterministic micro-benchmark suite for CPU/allocation hot paths. Run via ``python -m evals.perf_baseline``."""
from __future__ import annotations

import json
import statistics
import time
import tracemalloc

from agent.prompt_caching import apply_anthropic_cache_control
from agent.redact import redact_sensitive_text
from utils.text import strip_ansi

_CLEAN_NO_COLON = ("INFO ordinary log output line with numbers 12345 and paths /var/log/app.log " * 20 + "\n") * 120
_CLEAN_WITH_COLON = (
    '2026-12-15T12:00:00Z INFO user_id=42 status: ok path=/var/log/app.log msg="hello world" ' * 16 + "\n"
) * 120
_DIRTY_SECRET = (
    "INFO user request ok " * 40
    + "Bearer sk-ant-api03-abcdefghijklmnopqrstuvwxyz1234567890 "
    + "\x1b[32mok\x1b[0m\n"
) * 80
_ANSI_HEAVY = ("\x1b[38;5;196mERROR\x1b[0m normal line with text and \x1b]0;title\x07 end\n") * 2000
_MESSAGES = [{"role": "user", "content": "hello world " * 150} for _ in range(40)]
_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": f"tool_{i}",
            "description": "tool description " * 15,
            "parameters": {"type": "object", "properties": {"a": {"type": "string"}}},
        },
    }
    for i in range(60)
]


def _bench(name: str, fn, *, rounds: int = 11) -> dict:
    fn()
    samples: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter_ns()
        fn()
        samples.append((time.perf_counter_ns() - t0) / 1e6)
    samples.sort()
    tracemalloc.start()
    try:
        fn()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    q1 = samples[rounds // 4]
    q3 = samples[(3 * rounds) // 4]
    return {
        "name": name,
        "median_ms": round(statistics.median(samples), 3),
        "min_ms": round(samples[0], 3),
        "iqr_ms": round(q3 - q1, 3),
        "peak_traced_bytes": peak,
    }


def run_all() -> list[dict]:
    return [
        _bench("redact_clean_no_colon_180kb", lambda: [redact_sensitive_text(_CLEAN_NO_COLON) for _ in range(5)]),
        _bench("redact_clean_with_colon_180kb", lambda: [redact_sensitive_text(_CLEAN_WITH_COLON) for _ in range(5)]),
        _bench("redact_dirty_75kb", lambda: [redact_sensitive_text(_DIRTY_SECRET) for _ in range(5)]),
        _bench("strip_ansi_120kb", lambda: [strip_ansi(_ANSI_HEAVY) for _ in range(10)]),
        _bench("apply_anthropic_cache_control", lambda: [apply_anthropic_cache_control(_MESSAGES, _TOOLS) for _ in range(100)]),
    ]


if __name__ == "__main__":
    print(json.dumps(run_all(), indent=2))
