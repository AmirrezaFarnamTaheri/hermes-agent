"""Reproducible runtime, startup, memory-trace, and hot-path benchmark for PR #12.

Run via:
    python -m evals.agent_runtime_benchmark
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Callable

from hermes_platform.host.facts import os_family


def _rss_bytes_script() -> str:
    return (
        "import ctypes, os, sys, time; "
        "t0 = time.perf_counter(); "
        "import run_agent; "
        "dt = (time.perf_counter() - t0) * 1000.0; "
        "rss = 0; "
        "\ntry:\n"
        "  from hermes_platform.host.facts import os_family\n  if os_family() == 'win32':\n"
        "    class PMC(ctypes.Structure):\n"
        "      _fields_ = [('cb', ctypes.c_ulong), ('PageFaultCount', ctypes.c_ulong), "
        "('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t), "
        "('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t), "
        "('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t), "
        "('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t)]\n"
        "    p = PMC(); p.cb = ctypes.sizeof(PMC)\n"
        "    k32 = ctypes.windll.kernel32; k32.GetCurrentProcess.restype = ctypes.c_void_p\n"
        "    psapi = ctypes.windll.psapi; psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]\n"
        "    h = k32.GetCurrentProcess()\n"
        "    if psapi.GetProcessMemoryInfo(h, ctypes.byref(p), p.cb):\n"
        "      rss = int(p.WorkingSetSize)\n"
        "  else:\n"
        "    import resource; rss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * (1 if os_family() == 'darwin' else 1024)\n"
        "except Exception: rss = 0\n"
        "print(f'{dt:.2f}|{\"fastapi\" in sys.modules}|{\"mcp\" in sys.modules}|{rss}')"
    )


def _measure_startup(rounds: int = 5) -> dict:
    script = _rss_bytes_script()
    dts: list[float] = []
    rss_vals: list[int] = []
    has_fastapi = False
    has_mcp = False
    # One warm-up subprocess so filesystem caches are warm across BEFORE/AFTER.
    subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True, timeout=30)
    for _ in range(rounds):
        proc = subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True, timeout=30)
        dt_s, fa_s, mcp_s, rss_s = proc.stdout.strip().splitlines()[-1].split("|")
        dts.append(float(dt_s))
        has_fastapi = has_fastapi or (fa_s == "True")
        has_mcp = has_mcp or (mcp_s == "True")
        rss_vals.append(int(rss_s))
    return {
        "median_ms": statistics.median(dts),
        "min_ms": min(dts),
        "iqr_ms": _iqr(dts),
        "rss_mib": statistics.median(rss_vals) / (1024 * 1024),
        "fastapi": has_fastapi,
        "mcp": has_mcp,
    }


def _iqr(samples: list[float]) -> float:
    if len(samples) < 4:
        return 0.0
    qs = statistics.quantiles(samples, n=4)
    return qs[2] - qs[0]


def _bench(fn: Callable[[], object], *, rounds: int = 11, inner: int = 1) -> tuple[float, float, float, int, int]:
    fn()
    samples: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        for _ in range(inner):
            fn()
        dt = (time.perf_counter() - t0) * 1000.0 / inner
        samples.append(dt)
    tracemalloc.start()
    try:
        for _ in range(inner):
            fn()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return statistics.median(samples), min(samples), _iqr(samples), peak, rounds


def _build_fixtures() -> dict:
    msgs = [{"role": "system", "content": "You are Hermes Agent. " * 200}]
    for i in range(40):
        msgs.append({"role": "user", "content": f"Step {i}: inspect file src/mod_{i}.py and summarize findings."})
        msgs.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": f"call_{i}",
                "type": "function",
                "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": f"src/mod_{i}.py", "offset": 1, "limit": 200}),
                },
            }],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": f"call_{i}",
            "name": "read_file",
            "content": f"def fn_{i}(x):\n    return x + {i}\n" * 60,
        })

    tools_list = [
        {
            "type": "function",
            "function": {
                "name": f"tool_{i}",
                "description": f"Execute tool {i} with structured options and validation. " * 4,
                "parameters": {
                    "type": "object",
                    "properties": {
                        f"arg_{j}": {"type": "string", "description": f"Param {j} description"}
                        for j in range(8)
                    },
                    "required": ["arg_0"],
                },
            },
        }
        for i in range(45)
    ]

    api_kwargs = {
        "model": "claude-sonnet-4-5",
        "messages": msgs,
        "tools": tools_list,
        "temperature": 0.2,
        "max_tokens": 8192,
    }
    traj = [
        {"from": "human" if m["role"] == "user" else "gpt", "value": m.get("content") or json.dumps(m.get("tool_calls", []))}
        for m in msgs
    ]
    non_rep_64kb = "".join(f"Line {i:04d}: module_alpha_{i % 97}.fn_{i}(arg={i * 3})\n" for i in range(1350))[:65536]
    rep_18kb = "The quick brown fox jumps over the lazy dog in module alpha. " * 300
    return {
        "msgs": msgs,
        "tools_list": tools_list,
        "api_kwargs": api_kwargs,
        "traj": traj,
        "non_rep_64kb": non_rep_64kb,
        "rep_18kb": rep_18kb,
    }


def main() -> None:
    startup = _measure_startup(rounds=5)
    memory = "working set" if os_family() == "win32" else "peak RSS"
    print("=== STARTUP (subprocess warm import run_agent) ===")
    print(
        f"import run_agent: median={startup['median_ms']:.1f} ms  min={startup['min_ms']:.1f} ms  "
        f"iqr={startup['iqr_ms']:.1f} ms  {memory}={startup['rss_mib']:.1f} MiB  "
        f"fastapi={startup['fastapi']}  mcp={startup['mcp']}"
    )

    from agent.anthropic_message_convert import convert_tools_to_anthropic
    from agent.message_sanitization import _sanitize_messages_surrogates, _sanitize_structure_surrogates
    from agent.model_metadata import estimate_messages_tokens_rough
    from agent.model_metadata_token_memo import _MSG_TOKENS_CACHE
    from agent.repetition_guard import is_repetition_dominated, is_runaway_repetition
    from agent.trajectory import redact_trajectory_value
    from hermes_cli import config as config_mod
    from tools import schema_sanitizer

    fx = _build_fixtures()

    def cold_tokens() -> int:
        _MSG_TOKENS_CACHE.clear()
        return estimate_messages_tokens_rough(fx["msgs"])

    rows = []
    orig_home = os.environ.get("HERMES_HOME")
    try:
        with tempfile.TemporaryDirectory() as td:
            absent_home = Path(td) / "absent"
            absent_home.mkdir()
            present_home = Path(td) / "present"
            present_home.mkdir()
            (present_home / "config.yaml").write_text("model:\n  default: test-model\n", encoding="utf-8")

            os.environ["HERMES_HOME"] = str(absent_home)
            config_mod._LOAD_CONFIG_CACHE.clear()
            rows.append(("load_config (absent yaml)", *_bench(config_mod.load_config, inner=10)))
            rows.append(("load_config_readonly (absent yaml)", *_bench(config_mod.load_config_readonly, inner=10)))

            os.environ["HERMES_HOME"] = str(present_home)
            config_mod._LOAD_CONFIG_CACHE.clear()
            rows.append(("load_config (present yaml)", *_bench(config_mod.load_config, inner=10)))
            rows.append(("load_config_readonly (present yaml)", *_bench(config_mod.load_config_readonly, inner=10)))
    finally:
        if orig_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = orig_home

    rows.extend([
        ("estimate_messages_tokens_rough (121m warm)", *_bench(lambda: estimate_messages_tokens_rough(fx["msgs"]), inner=10)),
        ("estimate_messages_tokens_rough (121m cold)", *_bench(cold_tokens, inner=1)),
        ("sanitize_structure_surrogates (api_kwargs)", *_bench(lambda: _sanitize_structure_surrogates(fx["api_kwargs"]), inner=5)),
        ("sanitize_messages_surrogates (121m)", *_bench(lambda: _sanitize_messages_surrogates(fx["msgs"]), inner=10)),
        ("sanitize_tool_schemas (45 tools)", *_bench(lambda: schema_sanitizer.sanitize_tool_schemas(fx["tools_list"]), inner=5)),
        ("convert_tools_to_anthropic (45 tools)", *_bench(lambda: convert_tools_to_anthropic(fx["tools_list"]), inner=10)),
        ("is_repetition_dominated (64KB clean)", *_bench(lambda: is_repetition_dominated(fx["non_rep_64kb"]), inner=3)),
        ("is_runaway_repetition (64KB clean)", *_bench(lambda: is_runaway_repetition(fx["non_rep_64kb"]), inner=3)),
        ("is_repetition_dominated (18KB rep)", *_bench(lambda: is_repetition_dominated(fx["rep_18kb"]), inner=10)),
        ("is_runaway_repetition (18KB rep)", *_bench(lambda: is_runaway_repetition(fx["rep_18kb"]), inner=10)),
        ("redact_trajectory_value (121 turns)", *_bench(lambda: redact_trajectory_value(fx["traj"]), rounds=5, inner=1)),
    ])

    for size in (100, 2_000, 10_000):
        history = [
            {"role": "assistant", "content": [{"type": "text", "text": f"message {i}"}], "timestamp": i}
            for i in range(size)
        ]
        rows.append((f"token memo ({size} messages warm)",
                     *_bench(lambda history=history: estimate_messages_tokens_rough(history))))

    print("\n=== HOT PATHS (timing rounds | median_ms | min_ms | iqr_ms | separate tracemalloc peak B) ===")
    for name, med, mn, iqr, peak, rounds in rows:
        print(f"{name:44s} {rounds:2d} | {med:8.3f} ms | min={mn:8.3f} | iqr={iqr:6.3f} | peak={peak:10,d} B")


if __name__ == "__main__":
    main()
