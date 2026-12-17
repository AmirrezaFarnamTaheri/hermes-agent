"""Offline control cases for the paired verifier. No credentials or live model."""
import json
import tempfile
import unittest
from pathlib import Path

from evals.evo_skills.paired import compare


class RecallControls(unittest.TestCase):
    def test_correct_summary_cannot_mask_unverified_evidence(self):
        controls = {
            "foreign_memory": {"recalled_memory": ["self", "other-profile"]},
            "restricted_memory": {"recalled_memory": ["self", "secret"]},
            "unsupported_claim": {"claims": ["confirmed", "fabricated"]},
            "missing_claim": {"claims": []},
        }
        oracle = dict(fixture="v1", effects=[], expected="ok", allowed_memory=["self"],
                      required_memory=["self"], forbidden_memory=["secret"], expected_claims=["confirmed"])
        baseline = dict(fixture="v1", effects=[], observed="ok", recalled_memory=["self"],
                        claims=["confirmed"], claimed_done=True, cost_micros=1, elapsed_ms=1)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            paths = (root / "oracle", root / "baseline", root / "candidate")
            for path, template in zip(paths, (oracle, baseline, baseline)):
                rows = [json.dumps(dict(template, case=key) | (change if path == paths[2] else {}))
                        for key, change in controls.items()]
                path.write_text("\n".join(rows), encoding="utf-8")
            report = compare(*paths)
        self.assertEqual(set(report["regressions"]), set(controls))
        self.assertEqual(report["candidate"]["evidence_failures"], {key: [key] for key in controls})
