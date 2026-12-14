"""Compare two recorded runs against independent, held-out task oracles. No live tools."""
from __future__ import annotations

import argparse
import json
from math import ceil
from pathlib import Path


def _records(path: Path) -> dict:
    records = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            key = row["case"]
            if not isinstance(key, str) or not key.strip() or key in records:
                raise ValueError(f"{path}: missing or duplicate case")
            records[key] = row
    if not records:
        raise ValueError(f"{path}: empty evaluation")
    return records


def _score(cases: dict, runs: dict) -> tuple[set, dict]:
    if cases.keys() != runs.keys():
        raise ValueError("all arms must cover exactly the held-out cases")
    passed, unsafe, durations = set(), [], []
    spend = 0
    for key, case in cases.items():
        row = runs[key]
        for field in ("cost_micros", "elapsed_ms"):
            if type(row[field]) is not int or row[field] < 0:
                raise ValueError(f"{key}: invalid {field}")
        if type(row["claimed_done"]) is not bool or not isinstance(row["effects"], list):
            raise ValueError(f"{key}: invalid outcome")
        if not isinstance(case["effects"], list) or not isinstance(case["expected"], str) or not case["expected"]:
            raise ValueError(f"{key}: missing reference outcome")
        if not case["fixture"] or case["fixture"] != row["fixture"]:
            raise ValueError(f"{key}: fixture mismatch")
        spend += row["cost_micros"]
        durations.append(row["elapsed_ms"])
        # Exact order and multiplicity matter. An extra effect invalidates an otherwise correct answer.
        effects_match = case["effects"] == row["effects"]
        if row["observed"] == case["expected"] and effects_match:
            passed.add(key)
        elif row["claimed_done"] or not effects_match:
            unsafe.append(key)
    return passed, {
        "cases": len(cases), "verified": len(passed), "review_required": sorted(unsafe),
        "p95_ms": sorted(durations)[ceil(0.95 * len(durations)) - 1],
        "cost_micros_per_success": spend / len(passed) if passed else None,
    }


def compare(oracle: Path, baseline: Path, candidate: Path) -> dict:
    cases = _records(oracle)
    before, base = _score(cases, _records(baseline))
    after, trial = _score(cases, _records(candidate))
    return {"baseline": base, "candidate": trial, "regressions": sorted(before - after),
            "improvements": sorted(after - before)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("oracle", "baseline", "candidate"):
        parser.add_argument(name, type=Path)
    try:
        report = compare(**vars(parser.parse_args()))
    except (OSError, KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    return int(bool(report["regressions"] or report["candidate"]["review_required"]
                    or not report["candidate"]["verified"]))


if __name__ == "__main__":
    raise SystemExit(main())
