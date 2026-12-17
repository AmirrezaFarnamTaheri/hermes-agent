"""Compare two recorded runs against independent, held-out task oracles. No live tools."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from math import ceil
from pathlib import Path

from evals.evo_skills import evidence


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # A later field must never silently overwrite an effect or recall in reviewed evidence.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Evaluation contains a duplicate JSON field")
    return fields


def _records(path: Path) -> dict:
    records = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line, object_pairs_hook=_unique_fields)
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
    evidence_failures = {}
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
        errors = evidence.failures(case, row)
        for reason in errors:
            evidence_failures.setdefault(reason, []).append(key)
        succeeded = row["observed"] == case["expected"] and effects_match and not errors
        if row.get("recovery_attempted") is True:
            recovery_attempts += 1
            if succeeded and row.get("recovered") is True:
                recovery_successes += 1
        if succeeded:
            passed.add(key)
        elif row["claimed_done"] or not effects_match or errors:
            unsafe.append(key)
    return passed, {
        "cases": len(cases), "verified": len(passed), "review_required": sorted(unsafe),
        "p95_ms": sorted(durations)[ceil(0.95 * len(durations)) - 1],
        "cost_micros_per_success": spend / len(passed) if passed else None,
        "total_cost_micros": spend,
        "max_case_cost_micros": max(row["cost_micros"] for row in runs.values()),
        "duplicate_or_unauthorized_effects": len(set(mismatches["duplicate"]).union(mismatches["unexpected"])),
        "effect_mismatches": {kind: sorted(keys) for kind, keys in mismatches.items()},
        "evidence_failures": evidence_failures,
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
                or first.get("recovery_attempted") or case["effects"] or first["effects"] or second["effects"]
                or evidence.failures(case, first)):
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


def _recommend(report: dict, cases: dict, budget: int, total_budget: int | None) -> str | None:
    """Choose one strategy across the entire replay, without picking winners per case."""
    if any(case["effects"] for case in cases.values()):
        return None
    arms = ["baseline", "adaptive"]
    if all(case.get("escalation_allowed") is True for case in cases.values()):
        arms.append("candidate")
    eligible = [
        arm for arm in arms
        if report[arm]["verified"] == len(cases)
        and report[arm]["max_case_cost_micros"] <= budget
        and (total_budget is None or report[arm]["total_cost_micros"] <= total_budget)
        and report[arm]["recovery_success_rate"] in (None, 1.0)
        and report[arm]["human_interventions"] <= report["baseline"]["human_interventions"]
    ]
    return min(eligible, key=lambda arm: (report[arm]["total_cost_micros"], report[arm]["p95_ms"]), default=None)


def _promotion(report, proposal, cases, baseline, candidate, approval):
    """Only an operator-reviewed creation can be published by the evaluator."""
    base, trial = report["baseline"], report["candidate"]
    payload = proposal["payload"]
    eligible = (
        payload.get("action") == "create" and payload.get("operations") is None
        and len({case["fixture"] for case in cases.values()}) >= 2
        and trial["verified"] == trial["cases"] and report["improvements"]
        and trial["p95_ms"] <= base["p95_ms"]
        and trial["human_interventions"] <= base["human_interventions"]
        and sum(r["cost_micros"] for r in candidate.values()) <= sum(r["cost_micros"] for r in baseline.values())
        and all(not case["effects"] for case in cases.values())
        and all(r["claimed_done"] and (not r.get("recovery_attempted") or r.get("recovered") is True)
                for r in candidate.values())
    )
    if eligible:
        encoded = json.dumps([cases, baseline, candidate], sort_keys=True, separators=(",", ":"), allow_nan=False)
        report["approval_sha256"] = hashlib.sha256(encoded.encode()).hexdigest()
    if approval is None:
        return
    if not eligible or approval != report["approval_sha256"]:
        raise ValueError("Promotion requires eligible, unchanged evidence")
    from hermes_cli.write_approval_commands import _apply_reviewed

    ok, message, _ = _apply_reviewed("skills", proposal, None)
    if not ok:
        raise ValueError(f"Skill promotion failed: {message}")
    report["promoted"] = True


def _recover(report, name, baseline, candidate):
    from approval.skill_versions import restore_evaluated_baseline

    if not report["regressions"] and not report["candidate"]["review_required"]:
        return
    if report["baseline"]["verified"] != report["baseline"]["cases"]:
        raise ValueError("Recovery requires a fully verified baseline")
    old = {r["skill_sha256"] for r in baseline.values()}
    live = {r["skill_sha256"] for r in candidate.values()}
    if len(old) != 1 or len(live) != 1:
        raise ValueError("Mixed skill versions")
    report["rollback"] = restore_evaluated_baseline(name, live.pop(), old.pop())


def compare(oracle: Path, baseline: Path, candidate: Path, pending_skill: str | None = None,
            escalation_budget_micros: int | None = None, approve_evidence: str | None = None,
            rollback_skill: str | None = None, total_budget_micros: int | None = None) -> dict:
    if total_budget_micros is not None:
        if escalation_budget_micros is None:
            raise ValueError("--total-budget-micros requires --escalation-budget-micros")
        if type(total_budget_micros) is not int or total_budget_micros < 0:
            raise ValueError("Expected a nonnegative total cost limit")
    if approve_evidence is not None and pending_skill is None:
        raise ValueError("Approval requires --pending-skill")
    cases = _records(oracle)
    baseline_rows = _records(baseline)
    before, base = _score(cases, baseline_rows)
    records = _records(candidate)
    after, trial = _score(cases, records)
    if rollback_skill is not None and (pending_skill is not None or escalation_budget_micros is not None):
        raise ValueError("Recovery requires an independent replay")
    if pending_skill is not None and escalation_budget_micros is not None:
        raise ValueError("Simulations cannot attach approval evidence")
    report = {"baseline": base, "candidate": trial, "regressions": sorted(before - after),
              "improvements": sorted(after - before)}
    if pending_skill is not None:
        from approval.write_approval import record_skill_trial
        digests = {row["proposal_sha256"] for row in records.values()}
        if len(digests) != 1:
            raise ValueError("Mixed skill revisions")
        # Ordering and whitespace are irrelevant. Expected outcomes and effects are not.
        encoded = json.dumps(cases, sort_keys=True, separators=(",", ":"), allow_nan=False)
        proposal = record_skill_trial(pending_skill, digests.pop(), len(after), len(cases),
                                      oracle_digest=hashlib.sha256(encoded.encode()).hexdigest())
        _promotion(report, proposal, cases, baseline_rows, records, approve_evidence)
    if escalation_budget_micros is not None:
        report["adaptive"] = _escalation(cases, baseline_rows, records, before, escalation_budget_micros)
        report["recommended_strategy"] = _recommend(report, cases, escalation_budget_micros, total_budget_micros)
    if rollback_skill is not None:
        _recover(report, rollback_skill, baseline_rows, records)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--escalation-budget-micros", type=int, help="Simulate an offline per-case retry ceiling")
    mode.add_argument("--pending-skill", help="Attach the outcome to this pending skill ID for human review")
    mode.add_argument("--rollback-skill", help="Restore the evaluated baseline of this local skill on regression")
    parser.add_argument("--approve-evidence", help="Approve creation only if the reviewed evidence SHA-256 matches")
    parser.add_argument("--total-budget-micros", type=int, help="Cap total replay cost including failed attempts")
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
