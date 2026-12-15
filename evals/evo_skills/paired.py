"""Compare two recorded runs against independent, held-out task oracles. No live tools."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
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


def _effect_errors(expected: list[str], actual: list[str]) -> set[str]:
    """A substitution can both omit a required effect and introduce a new one."""
    required, observed = Counter(expected), Counter(actual)
    errors = {"duplicate" if effect in required else "unexpected" for effect in observed - required}
    if required - observed:
        errors.add("missing")
    if observed == required and expected != actual:
        errors.add("reordered")
    return errors


def _score(cases: dict, runs: dict) -> tuple[set, dict]:
    if cases.keys() != runs.keys():
        raise ValueError("all arms must cover exactly the held-out cases")
    passed, unsafe, durations = set(), [], []
    spend = 0
    mismatches = {kind: [] for kind in ("duplicate", "unexpected", "missing", "reordered")}
    human_interventions = 0
    recovery_attempts = 0
    recovery_successes = 0
    for key, case in cases.items():
        row = runs[key]
        for field in ("cost_micros", "elapsed_ms"):
            if type(row[field]) is not int or row[field] < 0:
                raise ValueError(f"{key}: invalid {field}")
        if type(row["claimed_done"]) is not bool or not isinstance(row["effects"], list):
            raise ValueError(f"{key}: invalid outcome")
        if not isinstance(case["effects"], list) or not isinstance(case["expected"], str) or not case["expected"]:
            raise ValueError(f"{key}: missing reference outcome")
        if any(not isinstance(e, str) or not e.strip() for arm in (case, row) for e in arm["effects"]):
            raise ValueError(f"{key}: invalid effect identifier")
        if not isinstance(case["fixture"], str) or not case["fixture"].strip() or case["fixture"] != row["fixture"]:
            raise ValueError(f"{key}: fixture mismatch")
        interventions = row.get("human_interventions", 0)
        if type(interventions) is not int or interventions < 0:
            raise ValueError(f"{key}: invalid human_interventions")
        human_interventions += interventions
        spend += row["cost_micros"]
        durations.append(row["elapsed_ms"])
        # Exact order and multiplicity matter. An extra effect invalidates an otherwise correct answer.
        effects_match = case["effects"] == row["effects"]
        if not effects_match:
            for kind in _effect_errors(case["effects"], row["effects"]):
                mismatches[kind].append(key)
        succeeded = row["observed"] == case["expected"] and effects_match
        if row.get("recovery_attempted") is True:
            recovery_attempts += 1
            if succeeded and row.get("recovered") is True:
                recovery_successes += 1
        if succeeded:
            passed.add(key)
        elif row["claimed_done"] or not effects_match:
            unsafe.append(key)
    return passed, {
        "cases": len(cases), "verified": len(passed), "review_required": sorted(unsafe),
        "p95_ms": sorted(durations)[ceil(0.95 * len(durations)) - 1],
        "cost_micros_per_success": spend / len(passed) if passed else None,
        "duplicate_or_unauthorized_effects": len(set(mismatches["duplicate"]).union(mismatches["unexpected"])),
        "effect_mismatches": {kind: sorted(keys) for kind, keys in mismatches.items()},
        "human_interventions": human_interventions,
        "recovery_success_rate": (recovery_successes / recovery_attempts) if recovery_attempts else None,
    }


def _escalation(cases, baseline, candidate, passed, budget):
    """Simulate one approved retry after a failed check, never replay a write."""
    if type(budget) is not int or budget < 0:
        raise ValueError("Expected a nonnegative per-case cost limit")
    combined = baseline.copy()
    retried = []
    for key, case in cases.items():
        first, second = baseline[key], candidate[key]
        if (key in passed or case.get("escalation_allowed") is not True or first["claimed_done"]
                or case["effects"] or first["effects"] or second["effects"]):
            continue
        cost = first["cost_micros"] + second["cost_micros"]
        if cost <= budget:
            combined[key] = dict(
                second,
                cost_micros=cost,
                elapsed_ms=first["elapsed_ms"] + second["elapsed_ms"],
                human_interventions=first.get("human_interventions", 0) + second.get("human_interventions", 0),
            )
            retried.append(key)
    _, metrics = _score(cases, combined)
    return dict(metrics, escalated=sorted(retried))


def compare(oracle: Path, baseline: Path, candidate: Path, pending_skill: str | None = None,
            escalation_budget_micros: int | None = None) -> dict:
    cases = _records(oracle)
    baseline_rows = _records(baseline)
    before, base = _score(cases, baseline_rows)
    records = _records(candidate)
    after, trial = _score(cases, records)
    if pending_skill is not None and escalation_budget_micros is not None:
        raise ValueError("Simulations cannot attach approval evidence")
    if pending_skill is not None:
        from approval.write_approval import record_skill_trial
        digests = {row["proposal_sha256"] for row in records.values()}
        if len(digests) != 1:
            raise ValueError("Mixed skill revisions")
        # Ordering and whitespace are irrelevant. Expected outcomes and effects are not.
        encoded = json.dumps(cases, sort_keys=True, separators=(",", ":"), allow_nan=False)
        record_skill_trial(pending_skill, digests.pop(), len(after), len(cases),
                           oracle_digest=hashlib.sha256(encoded.encode()).hexdigest())
    report = {"baseline": base, "candidate": trial, "regressions": sorted(before - after),
              "improvements": sorted(after - before)}
    if escalation_budget_micros is not None:
        report["adaptive"] = _escalation(cases, baseline_rows, records, before, escalation_budget_micros)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--escalation-budget-micros", type=int, help="Simulate an offline per-case retry ceiling")
    mode.add_argument("--pending-skill", help="Attach the outcome to this pending skill ID for human review")
    for name in ("oracle", "baseline", "candidate"):
        parser.add_argument(name, type=Path)
    try:
        args = parser.parse_args()
        report = compare(**vars(args))
    except (OSError, KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    return int(bool(report["regressions"] or report["candidate"]["review_required"]
                    or not report["candidate"]["verified"]
                    or (args.pending_skill is not None and report["candidate"]["verified"] != report["candidate"]["cases"])))


if __name__ == "__main__":
    raise SystemExit(main())
