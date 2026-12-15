"""Boundary, fallback, surrogate, and adversarial ANSI tests for ``utils.text``."""

import random
import time
from types import SimpleNamespace

import pytest

import utils.text as text_mod


def test_python_fallback_matches_rust_when_disabled(monkeypatch):
    samples = [
        "",
        "plain ascii output",
        "\x1b[32mhi\x1b[0m\x1b]0;t\x07\x1b[12\x1b]\x1bP\x1b \x1b",
        "\u009b31mr\u009b\u009do\u009ck\u009du",
        "\x1b[31mhi\x1b[0m\r\nnext\r\x00\x07\t\n",
        "a\U0001f3f4\U000e0067\U000e0062\U000e0073\U000e0063\U000e0074\U000e007f\U000e0041\u202eb\u200dc",
        "emoji \U0001f680 \U000e0041 hidden",
    ]
    rust_mod = text_mod._rust_text_utils
    if rust_mod is not None:
        for s in samples:
            assert text_mod.strip_ansi(s) == text_mod._py_strip_ansi(s)
            assert text_mod.sanitize_display_text(s) == text_mod._py_sanitize_display_text(s)
            assert text_mod.strip_unicode_tags(s) == text_mod._py_strip_unicode_tags(s)
            assert text_mod.strip_tool_metadata_text(s) == text_mod._py_strip_tool_metadata_text(s)

    monkeypatch.setattr(text_mod, "_rust_text_utils", None)
    for s in samples:
        assert text_mod.strip_ansi(s) == text_mod._py_strip_ansi(s)
        assert text_mod.sanitize_display_text(s) == text_mod._py_sanitize_display_text(s)
        assert text_mod.strip_unicode_tags(s) == text_mod._py_strip_unicode_tags(s)
        assert text_mod.strip_tool_metadata_text(s) == text_mod._py_strip_tool_metadata_text(s)


def test_lone_surrogates_fall_back_safely_without_raising():
    assert text_mod.strip_ansi("\x1b[31m\udce2hello\x1b[0m") == "\udce2hello"
    assert text_mod.sanitize_display_text("\x1b[31m\udce2\x00hi\r\n\x1b[0m") == "\udce2hi\n"
    assert text_mod.strip_unicode_tags("\udce2\U000e0041tag") == "\udce2tag"
    assert text_mod.strip_tool_metadata_text("\udce2\U000e0041\u202ebidi") == "\udce2bidi"


def test_unterminated_osc_repeat_native_is_linear():
    if text_mod._rust_text_utils is None:
        pytest.skip("compiled text_utils_rs extension not installed")
    payload = "\x1b]" * 50_000
    t0 = time.perf_counter()
    assert text_mod.strip_ansi(payload) == ""
    assert (time.perf_counter() - t0) < 2.0


def test_unterminated_osc_python_fallback_correctness(monkeypatch):
    monkeypatch.setattr(text_mod, "_rust_text_utils", None)
    assert text_mod.strip_ansi("\x1b]" * 200) == ""
    t0 = time.perf_counter()
    assert text_mod.strip_ansi("\x1b]" * 50_000) == ""
    assert text_mod.strip_ansi("\x1bP" * 50_000 + "\x07") == "\x07"
    assert (time.perf_counter() - t0) < 2.0


def test_differential_fuzz_rust_vs_python_and_broken_loader(monkeypatch):
    rng = random.Random(42)
    atoms = [
        "abc", " ", "\n", "\r\n", "\t", "\x00", "\x07", "\x1b[31m", "\x1b[0m",
        "\x1b]", "\x1bP", "\x1b\\", "\x1b(B", "\x1bOA", "\x9b32m", "\x9d0;", "\x9c",
        "\U0001f680", "\U0001f3f4\U000e0067\U000e0062\U000e007f", "\U000e0041", "\u202e", "\u2066",
    ]
    corpus = ["".join(rng.choices(atoms, k=rng.randint(1, 30))) for _ in range(200)]
    if text_mod._rust_text_utils is not None:
        for sample in corpus:
            assert text_mod.strip_ansi(sample) == text_mod._py_strip_ansi(sample)
            assert text_mod.sanitize_display_text(sample) == text_mod._py_sanitize_display_text(sample)
            assert text_mod.strip_unicode_tags(sample) == text_mod._py_strip_unicode_tags(sample)
            assert text_mod.strip_tool_metadata_text(sample) == text_mod._py_strip_tool_metadata_text(sample)

    # An incomplete native module missing required entrypoints must be rejected by validation.
    assert text_mod._validated_rust_module(SimpleNamespace(strip_ansi=lambda s: s)) is None
    monkeypatch.setattr(text_mod, "_rust_text_utils", None)
    for sample in corpus[:25]:
        assert text_mod.strip_ansi(sample) == text_mod._py_strip_ansi(sample)


def test_legacy_native_exports_survive_missing_repetition_guard(monkeypatch):
    import importlib.util
    from pathlib import Path
    import sys

    root = Path(__file__).resolve().parents[2] / "rust/text-utils-rs/python/text_utils_rs"
    spec = importlib.util.spec_from_file_location("legacy_text", root / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    old = SimpleNamespace(strip_ansi=str, sanitize_display_text=str, strip_unicode_tags=str, strip_tool_metadata_text=str)
    monkeypatch.setitem(sys.modules, "legacy_text._native", old)
    spec.loader.exec_module(module)
    assert module.strip_ansi is old.strip_ansi
    assert not callable(getattr(module, "is_repetition_dominated", None))
