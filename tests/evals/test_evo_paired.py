import json

import pytest

from evals.evo_skills.paired import compare


def test_replay_flags_duplicates_and_counts_failed_attempt_cost(tmp_path):
    def write(name, rows):
        path = tmp_path / name
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return path

    cases = [dict(case=k, fixture="v1", expected="ok", effects=["save"]) for k in ("a", "b", "c")]
    oracle = write("oracle", cases)
    runs = [dict(case=k, fixture="v1", observed="ok", effects=["save"], claimed_done=True,
                 cost_micros=3, elapsed_ms=10) for k in ("a", "b", "c")]
    base = write("base", runs)
    trial = write("trial", [runs[0], dict(runs[1], effects=["save", "save"]),
                            dict(runs[2], observed="missing", elapsed_ms=100)])
    report = compare(oracle, base, trial)
    assert report["regressions"] == ["b", "c"]
    assert report["candidate"]["review_required"] == ["b", "c"]
    assert report["candidate"]["cost_micros_per_success"] == 9
    assert report["candidate"]["p95_ms"] == 100
    for invalid in (runs[:1], runs + runs, [dict(r, fixture="v2") for r in runs]):
        with pytest.raises(ValueError):
            compare(oracle, base, write("bad", invalid))
