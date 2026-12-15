"""Offline selector benchmark. Run with python -m evals.admission_benchmark."""
from __future__ import annotations

import json
import statistics
import time
import tracemalloc
from types import SimpleNamespace

from agent.credential_pool_admission import PoolAdmissionState


def measure(size: int, groups: int) -> dict:
    entries = [SimpleNamespace(id=str(i), extra={"quota_group": str(i % groups), "rpm_limit": 60})
               for i in range(size)]
    admission = PoolAdmissionState()

    def select():
        return admission.filter_admitted(entries, all_entries=entries, sole_credential=False, now=100)

    if select() != entries:
        raise RuntimeError("selector changed eligibility")
    samples = []
    for _ in range(11):
        start = time.process_time_ns()
        select()
        samples.append(time.process_time_ns() - start)
    tracemalloc.start()
    try:
        select()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {"credentials": size, "groups": groups, "median_cpu_ms": statistics.median(samples) / 1e6,
            "peak_traced_bytes": peak}


if __name__ == "__main__":
    print(json.dumps([measure(n, g) for n, g in ((8, 2), (128, 8), (512, 16), (512, 1))], indent=2))
