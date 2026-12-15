"""Regression and differential parity tests for agent runtime/startup/sanitization optimizations (PR #12)."""

from __future__ import annotations

import copy
import math
import os
import random
import subprocess
import sys
from collections import Counter
from pathlib import Path

from agent import repetition_guard as rg
from agent.anthropic_message_convert import convert_tools_to_anthropic
from agent.context_compressor import _DB_PERSISTED_MARKER
from agent.message_sanitization import (
    _sanitize_messages_surrogates,
    _sanitize_structure_surrogates,
)
from agent.model_metadata import (
    _estimate_message_tokens_cached,
    estimate_messages_tokens_rough,
)
from agent.model_metadata_token_memo import _MSG_TOKENS_CACHE
from hermes_cli import config as config_mod
from tools import schema_sanitizer

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ref_window_count_dominated(text: str) -> bool:
    n = len(text)
    window = rg._REPEAT_WINDOW
    needed = max(rg._MIN_REPEAT_COUNT, math.ceil(n * rg._DOMINANCE_RATIO / window))
    counts: dict[str, int] = {}
    for i in range(n - window + 1):
        key = text[i : i + window]
        c = counts.get(key, 0) + 1
        if c >= needed:
            return True
        counts[key] = c
    return False


def _ref_is_repetition_dominated(text: str) -> bool:
    if not isinstance(text, str):
        return False
    n = len(text)
    if n < rg.MIN_FRAGMENT_LENGTH:
        return False
    counts = Counter(norm for norm in (line.strip() for line in text.splitlines()) if norm)
    if any(c >= rg._MIN_REPEAT_COUNT and c * len(line) >= n * rg._DOMINANCE_RATIO for line, c in counts.items()):
        return True
    return _ref_window_count_dominated(text) or rg._periodic_run_dominated(text, n)


def test_repetition_guard_differential_parity(monkeypatch):
    rng = random.Random(42)
    samples: list[str] = [
        "a" * 399,
        "a" * 400,
        "a" * 600,
        "a" * 6000,
        "ab" * 300,
        "ab" * 3000,
        ("x" * 19 + "_") * 320,
        ("y" * 20 + "!") * 310,
        ("z" * 29 + "?") * 220,
        ("q" * 61 + "\n") * 90,
        "".join(f"Line {i:04d}: alpha_{i % 97}.fn({i * 3})\n" for i in range(200)),
        ("Header.\u2028" + "Same body line repeated many times.\x1c" * 30),
        "سلام دنیای کدنویسی مدرن هرمس ایجنت! " * 35,
        "\ud800" * 500,
        ("clean\udfffsegment-" + "0123456789" * 6) * 20,
    ]
    # Sparse/overlapping 60-char repeat embedded in non-repetitive noise past Pigeonhole threshold (n > 4800)
    win = "REPEAT_UNIT_" + "0123456789abcdef" * 3
    assert len(win) == 60
    noise = list("".join(rng.choice("abcdefghijklmnopqrstuvwxyz0123456789 ") for _ in range(5600)))
    for k in range(52):
        pos = k * 97 + (k % 20)
        noise[pos : pos + 60] = list(win)
    samples.append("".join(noise))

    for text in samples:
        expected = _ref_is_repetition_dominated(text)
        # Always verify both the active path (Rust if loaded, else Python) AND pure-Python path
        assert rg.is_repetition_dominated(text) is expected
        if not text.isascii():
            # Ensure Python path also agrees on every case including surrogates/Unicode line breaks
            with monkeypatch.context() as mp:
                mp.setattr(rg, "_NATIVE_IS_REPETITION_DOMINATED", None)
                assert rg.is_repetition_dominated(text) is expected
        try:
            text.encode("utf-8")
            assert rg._window_count_dominated(text, len(text)) is _ref_window_count_dominated(text)
        except UnicodeEncodeError:
            assert rg._window_count_dominated(text, len(text)) is _ref_window_count_dominated(text)


def test_connectors_tool_defers_heavy_web_and_mcp_imports():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, tools.connectors.tool as t; "
            "assert hasattr(t, 'manage_connections'); "
            "assert 'fastapi' not in sys.modules, 'fastapi eagerly imported'; "
            "assert 'mcp' not in sys.modules, 'mcp eagerly imported'; "
            "print('OK')",
        ],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "OK" in proc.stdout


def test_config_absent_yaml_cache_and_invalidation(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    config_mod._LOAD_CONFIG_CACHE.clear()
    config_mod._RAW_CONFIG_CACHE.clear()

    first = config_mod.load_config()
    second = config_mod.load_config_readonly()
    assert isinstance(first, config_mod.EmptyConfigRead)
    assert str(tmp_path / "config.yaml") in config_mod._LOAD_CONFIG_CACHE
    assert second is config_mod.load_config_readonly()

    # Mutating cloned result must never corrupt cached readonly view
    first["terminal"]["backend"] = "mutated-backend"
    assert config_mod.load_config_readonly()["terminal"]["backend"] != "mutated-backend"

    # Creating, updating, and removing config.yaml invalidates immediately
    cfg = tmp_path / "config.yaml"
    cfg.write_text("model:\n  default: custom-v1\n", encoding="utf-8")
    assert config_mod.load_config()["model"]["default"] == "custom-v1"
    cfg.write_text("model:\n  default: custom-v2-longer\n", encoding="utf-8")
    assert config_mod.load_config()["model"]["default"] == "custom-v2-longer"
    cfg.unlink()
    re_absent = config_mod.load_config()
    assert isinstance(re_absent, config_mod.EmptyConfigRead)


def test_schema_sanitizer_and_anthropic_convert_equivalence():
    raw_tools = [
        {
            "type": "function",
            "function": {
                "name": "complex_tool",
                "description": "Tests schema normalization",
                "parameters": {
                    "type": "object",
                    "allOf": [{"required": ["a"]}],
                    "properties": {
                        "a": {"anyOf": [{"type": "string"}, {"type": "null"}], "description": "opt"},
                        "nested": {
                            "anyOf": [
                                {"oneOf": [{"type": "integer"}, {"type": "null"}], "default": 3},
                                {"type": "null"},
                            ]
                        },
                        "ref_field": {"$ref": "#/$defs/Item", "default": {"x": 1}},
                        "flag": {"type": "boolean", "required": True},
                        "bare": "string",
                    },
                    "required": ["a"],
                    "$defs": {"Item": {"type": "object", "properties": {"x": {"type": "integer"}}}},
                },
            },
        }
    ]
    snapshot = copy.deepcopy(raw_tools)
    sanitized = schema_sanitizer.sanitize_tool_schemas(raw_tools)
    assert raw_tools == snapshot

    params = sanitized[0]["function"]["parameters"]
    assert "allOf" not in params
    assert params["properties"]["a"] == {"type": "string", "nullable": True, "description": "opt"}
    assert params["properties"]["nested"] == {"type": "integer", "nullable": True, "default": 3}
    assert "default" not in params["properties"]["ref_field"]
    assert params["properties"]["bare"] == {"type": "string"}
    assert set(params["required"]) == {"a", "flag"}

    anthropic_raw = convert_tools_to_anthropic(raw_tools)
    assert anthropic_raw[0]["input_schema"]["properties"]["a"] == {"type": "string", "description": "opt"}
    assert anthropic_raw[0]["input_schema"]["properties"]["nested"] == {"type": "integer", "default": 3}

    anthropic_plain = convert_tools_to_anthropic([
        {
            "type": "function",
            "function": {
                "name": "plain_tool",
                "description": "No unions",
                "parameters": {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]},
            },
        }
    ])
    assert anthropic_plain[0]["input_schema"] == {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}


def test_message_sanitization_surrogates_and_marker():
    msgs = [
        {"role": "user", "content": "pure ascii unchanged", _DB_PERSISTED_MARKER: True},
        {
            "role": "assistant",
            "content": [{"type": "text", "text": "bad\ud800pair"}],
            "tool_calls": [
                {"id": "call_\ud801", "function": {"name": "fn\ud802", "arguments": '{"a":"ok"}'}},
            ],
            "reasoning_details": [{"sig": "ok\udfff"}],
            _DB_PERSISTED_MARKER: True,
        },
    ]
    changed = _sanitize_messages_surrogates(msgs)
    assert changed is True
    assert msgs[0].get(_DB_PERSISTED_MARKER) is True
    assert _DB_PERSISTED_MARKER not in msgs[1]
    assert msgs[1]["content"][0]["text"] == "bad\ufffdpair"
    assert msgs[1]["tool_calls"][0]["id"] == "call_\ufffd"
    assert msgs[1]["tool_calls"][0]["function"]["name"] == "fn\ufffd"
    assert msgs[1]["reasoning_details"][0]["sig"] == "ok\ufffd"

    payload = {"top": "ascii", "nested": ["good", {"surr": "x\ud83dy"}], "flag": True}
    assert _sanitize_structure_surrogates(payload) is True
    assert payload["nested"][1]["surr"] == "x\ufffdy"


def test_token_memo_batch_consistency():
    _MSG_TOKENS_CACHE.clear()
    msgs = [
        {"role": "system", "content": "System prompt", "timestamp": 123.0},
        {"role": "user", "content": "Hello", "display_metadata": {"inline_diff": "x" * 5000}},
        {"role": "assistant", "content": "Answer", "message_uid": "uid-1"},
    ]
    batched = estimate_messages_tokens_rough(msgs)
    single_sum = sum(_estimate_message_tokens_cached(m, 0) for m in msgs)
    # _estimate_message_tokens_cached checks cached image count * current_image_token_cost when cached directly;
    # run batched again and verify idempotence + exact equality across both warm calls
    assert estimate_messages_tokens_rough(msgs) == batched
    assert batched == single_sum


def test_long_history_bounds_fingerprint_batches(monkeypatch):
    from agent import model_metadata_token_memo as memo

    sizes = []
    lookup = memo.lookup_message_tokens_batch

    def observe(keys):
        sizes.append(len(keys))
        return lookup(keys)

    monkeypatch.setattr(memo, "lookup_message_tokens_batch", observe)
    messages = [{"role": "user", "content": f"message {i}"} for i in range(2051)]
    expected = sum(_estimate_message_tokens_cached(msg, 0) for msg in messages)
    assert estimate_messages_tokens_rough(messages) == expected
    assert sum(sizes) == len(messages)
    assert max(sizes) <= 128
