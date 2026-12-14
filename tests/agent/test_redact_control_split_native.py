"""Boundary, fallback, and lone-surrogate tests for ``agent.redact_control_split``."""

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
