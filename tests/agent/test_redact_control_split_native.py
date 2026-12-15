"""Boundary, fallback, and lone-surrogate tests for ``agent.redact_control_split``."""

import random
import sys
from pathlib import Path
from types import SimpleNamespace

import agent.redact_control_split as rcs
from agent.redact import redact_sensitive_text


def test_python_fallback_matches_rust_for_strip_shadow(monkeypatch):
    samples = [
        "clean text",
        "\x1b[32msk-abc\x1b[0m\nnext\tcol",
        "tok\u200b-\x1bOAx",
        "unicode \U0001f680 \x1b[1mval\x1b[0m",
    ]
    if rcs._RUST_STRIP_SHADOW is not None:
        for s in samples:
            rs_shadow, rs_noise, rs_idx = rcs.strip_shadow(s)
            py_shadow, py_noise, py_idx = rcs._py_strip_shadow(s)
            assert rs_shadow == py_shadow
            assert bytes(rs_noise) == bytes(py_noise)
            assert rs_idx == py_idx

    monkeypatch.setattr(rcs, "_RUST_STRIP_SHADOW", None)
    for s in samples:
        shadow, noise, idx = rcs.strip_shadow(s)
        py_shadow, py_noise, py_idx = rcs._py_strip_shadow(s)
        assert shadow == py_shadow
        assert bytes(noise) == bytes(py_noise)
        assert idx == py_idx


def test_lone_surrogates_in_split_secret_still_redact_without_raising():
    secret = "\x1b[32msk-proj-\udce2superSecretValue1234567890\x1b[0m"
    shadow, noise, _idx = rcs.strip_shadow(secret)
    assert "\udce2" in shadow
    assert len(noise) == len(secret)
    out = redact_sensitive_text("\x1b[32msk-\nprojSuperSecretValue1234567890\x1b[0m \udce2", force=True)
    assert "SuperSecretValue" not in out
    assert "\udce2" in out


def test_differential_fuzz_strip_shadow_and_incomplete_native():
    assert rcs._validated_strip_shadow(SimpleNamespace()) is None
    rng = random.Random(42)
    atoms = [
        "sk-abc", "123=", "next\nline", "\tcol", "\x1b[32m", "\x1b[0m",
        "\x1bOA", "\x1b(B", "\x9b1m", "\u200b", "\ufeff", "\U0001f680",
    ]
    for _ in range(150):
        sample = "".join(rng.choices(atoms, k=rng.randint(1, 24)))
        py_shadow, py_noise, py_idx = rcs._py_strip_shadow(sample)
        rs_shadow, rs_noise, rs_idx = rcs.strip_shadow(sample)
        assert rs_shadow == py_shadow
        assert bytes(rs_noise) == bytes(py_noise)
        assert rs_idx == py_idx


def test_prefix_and_ascii_matchers_and_swallowed_inner_prefix():
    import agent.redact as r

    assert r._has_known_prefix_substring("Bearer sk-abc") is True
    assert r._has_known_prefix_substring("\udce2sk-abc") is True
    assert r._has_known_prefix_substring("clean log line") is False

    pm = rcs.make_prefix_matcher(["sk-", "ghp_"])
    if rcs._RUST_PREFIX_MATCHER_CLS is None:
        assert pm is None
    else:
        assert pm is not None
        assert pm.matches("Bearer sk-abc") is True
        assert pm.matches("Bearer SK-abc") is False
        assert pm.matches("clean log line") is False

        am = rcs.make_ascii_keyword_matcher(["cookie", "authorization"])
        assert am is not None
        assert am.matches("X-Header Authorization: x") is True
        assert am.matches("normal text") is False

    # Swallowed match inside a glued identifier still triggers when has_inner_prefix is passed.
    glued = "1//0something-sk-ant-api03-abcdefghijklmnop1234567890"
    masked = redact_sensitive_text(glued, force=True)
    assert "abcdefghijklmnop" not in masked
    assert rcs.make_prefix_matcher(["a"]) is not None or rcs._RUST_PREFIX_MATCHER_CLS is None


def test_strip_only_native_package_remains_importable(monkeypatch):
    # Simulate a checkout updated while its in-tree extension still has the older ABI.
    package = "redact_control_split_rs"
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "rust" / "redact-control-split-rs" / "python"))
    monkeypatch.setitem(sys.modules, package, None)
    del sys.modules[package]
    native = SimpleNamespace(strip_shadow=rcs._py_strip_shadow)
    monkeypatch.setitem(sys.modules, package + "._native", native)
    loaded = rcs._load_rust_module()
    assert loaded.strip_shadow is native.strip_shadow
    assert loaded.PrefixMatcher is None
    assert loaded.AsciiKeywordMatcher is None


def test_overlapping_prefix_can_extend_beyond_first_match():
    for separator in ("", "\u200b"):
        text = "1//0" + "A" * 20 + "-1/" + separator + "/0" + "B" * 20
        masked = redact_sensitive_text(text, force=True)
        assert "A" * 20 not in masked
        assert "B" * 20 not in masked
